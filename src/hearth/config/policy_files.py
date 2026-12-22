"""Validated policy files and identities, independent of secret-bearing settings."""

import errno
import hashlib
import ipaddress
import json
import os
import re
import stat
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

from hearth.config.egress import RouteName
from hearth.system.files import open_nofollow


class PolicyError(ValueError):
    """A safe policy diagnostic: never includes values from the input file."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


def _label(value: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", value))


class HostPolicy(_Frozen):
    host: str
    deny: StrictBool = False
    deny_subdomains: tuple[str, ...] = ()
    min_interval_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    max_concurrency: int | None = Field(default=None, ge=1)
    retry_on_block: StrictBool = True
    fallback: StrictBool = True
    connected_browser: StrictBool = True
    egress: RouteName | None = None
    note: str | None = None

    @field_validator("host")
    @classmethod
    def bare_hostname(cls, value: str) -> str:
        # IP literals are also host targets, including local fixture servers and IPv6.
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
        try:
            host = value.rstrip(".").encode("idna").decode("ascii").lower()
        except UnicodeError:
            host = ""
        if not host or len(host) > 253 or not all(_label(part) for part in host.split(".")):
            raise ValueError(
                "Expected a bare hostname, e.g. example-forum.com (no URL or wildcard)"
            )
        return host

    @field_validator("deny_subdomains")
    @classmethod
    def subdomain_labels(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not all(_label(part) for part in value):
            raise ValueError(
                'Expected subdomain labels, e.g. ["api", "trpc"] (no dots or wildcard)'
            )
        return tuple(part.lower() for part in value)


class _PolicyFile(_Frozen):
    policy: tuple[HostPolicy, ...] = ()


class PolicySettings(_Frozen):
    default_min_interval_s: float = Field(default=1.0, ge=0, allow_inf_nan=False)
    default_jitter_s: float = Field(default=0.5, ge=0, allow_inf_nan=False)
    default_max_concurrency: int = Field(default=2, ge=1)
    allow_private_hosts: bool = False
    # A request with no response headers after this long stops holding its host; 0 never.
    silent_after_s: float = Field(default=1.0, ge=0, allow_inf_nan=False)


class _HomePolicyFile(_PolicyFile):
    policy_defaults: PolicySettings = PolicySettings()


class PolicyIdentity(_Frozen):
    path: Path
    exists: bool
    size: int | None = None
    mtime_ns: int | None = None
    sha256: str | None = None


def policy_token(policy: dict[str, object]) -> str:
    payload = json.dumps(policy, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


type FileStamp = tuple[Path, int, int, int, int, int, int] | tuple[Path]
MAX_POLICY_BYTES = 64 * 1024
_NOT_REGULAR = "expected a regular file (no symlinks or special files)"


def file_stamp(path: Path) -> FileStamp:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return (_resolved_policy_path(path),)
    # Resolve only regular files: a self-referential symlink must be refused as a
    # special file, not raise from Path.resolve before validation can report it.
    resolved = _resolved_policy_path(path) if stat.S_ISREG(info.st_mode) else path.absolute()
    return (resolved, *_facts(info))


def file_changed(path: Path, stamp: FileStamp) -> bool:
    """Whether the file is another than the one `stamp` was taken of.

    Every browser request asks this many times. The same device, inode, times and size are the
    same file whatever leads to it, so the path is not resolved again (`file_stamp` does).
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return len(stamp) != 1
    return stamp[1:] != _facts(info)


def _facts(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_mode,
    )


def _resolved_policy_path(path: Path) -> Path:
    try:
        return path.resolve()
    except RuntimeError:
        # A regular file can become a symlink loop between lstat and resolution.
        raise PolicyError(
            f"Cannot inspect policy from {path}: cannot resolve to a regular file"
        ) from None


class PolicySource(_Frozen):
    identity: PolicyIdentity
    rules: tuple[HostPolicy, ...] = ()
    stamp: FileStamp

    @property
    def path(self) -> Path:
        return self.identity.path


def machine_policy_path() -> tuple[Path, bool]:
    override = os.environ.get("HEARTH_POLICY_FILE")
    path = Path(override) if override is not None else Path.home() / ".config/hearth/policy.toml"
    return path.expanduser().absolute(), override is not None


def _validation_location(error: ValidationError) -> str:
    # Only known field names/indexes are reported; arbitrary input keys may contain secrets.
    locations = []
    fields = HostPolicy.model_fields
    for detail in error.errors(include_input=False, include_context=False, include_url=False):
        loc = detail["loc"]
        if loc and loc[0] == "policy_defaults":
            field = loc[1] if len(loc) > 1 and loc[1] in PolicySettings.model_fields else None
            locations.append("policy_defaults" + (f".{field}" if field else ""))
            continue
        index = loc[1] if len(loc) > 1 and isinstance(loc[1], int) else None
        field = loc[2] if len(loc) > 2 and loc[2] in fields else None
        location = f"policy[{index}]" if index is not None else "policy"
        if field:
            location += f".{field}"
        if field == "host":
            location += ": expected bare hostname, e.g. example-forum.com"
        elif field == "deny_subdomains":
            location += ': expected labels, e.g. ["api", "trpc"]'
        locations.append(location)
    return ", ".join(dict.fromkeys(locations))


def _read_policy(path: Path, prefix: str, *, required: bool) -> tuple[bytes, FileStamp]:
    try:
        before = file_stamp(path)
        if len(before) == 1 and not required:
            return b"", before
        if len(before) != 1:
            _check_regular(before[6], before[3], prefix)
        # Not waiting also closes the lstat/open race with a FIFO replacement; refusing a link
        # prevents a final-component symlink swap. Validate the opened descriptor too.
        descriptor = open_nofollow(path, os.O_RDONLY, wait=False)
        with os.fdopen(descriptor, "rb") as stream:
            opened = os.fstat(stream.fileno())
            _check_regular(opened.st_mode, opened.st_size, prefix)
            raw = stream.read(MAX_POLICY_BYTES + 1)
            _check_regular(opened.st_mode, len(raw), prefix)
        stamp = file_stamp(path)
        if (
            stamp != before
            or len(stamp) == 1
            or (opened.st_dev, opened.st_ino) != (stamp[1], stamp[2])
        ):
            raise PolicyError(f"{prefix}: file changed while reading; retry")
        return raw, stamp
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            # O_NOFOLLOW met a symlink. Python 3.13+ no longer raises for a loop in
            # Path.resolve, so a file swapped for a symlink is refused here instead.
            raise PolicyError(f"{prefix}: {_NOT_REGULAR}") from None
        raise PolicyError(f"{prefix}: {exc.strerror or type(exc).__name__}") from None


def _check_regular(mode: int, size: int, prefix: str) -> None:
    if not stat.S_ISREG(mode):
        raise PolicyError(f"{prefix}: {_NOT_REGULAR}")
    if size > MAX_POLICY_BYTES:
        raise PolicyError(f"{prefix}: exceeds the 64 KB policy file limit")


def policy_document(
    path: Path, layer: Literal["home", "machine"], *, required: bool
) -> tuple[dict[str, Any], bytes, FileStamp]:
    prefix = f"Cannot load {layer} policy from {path}"
    raw, stamp = _read_policy(path, prefix, required=required)
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise PolicyError(f"{prefix}: invalid TOML or UTF-8") from None
    return data, raw, stamp


def load_policy(path: Path, layer: Literal["home", "machine"], *, required: bool) -> PolicySource:
    prefix = f"Cannot load {layer} policy from {path}"
    data, raw, stamp = policy_document(path, layer, required=required)
    if len(stamp) == 1:
        return PolicySource(identity=PolicyIdentity(path=stamp[0], exists=False), stamp=stamp)
    try:
        policy = (
            _PolicyFile.model_validate(data)
            if layer == "machine"
            else _HomePolicyFile.model_validate(
                {
                    "policy": data.get("policy", ()),
                    "policy_defaults": data.get("policy_defaults", {}),
                }
            )
        )
    except ValidationError as exc:
        raise PolicyError(f"{prefix}: invalid {_validation_location(exc)}") from None
    return PolicySource(
        identity=PolicyIdentity(
            path=stamp[0],
            exists=True,
            size=len(raw),
            mtime_ns=stamp[4],
            sha256=hashlib.sha256(raw).hexdigest(),
        ),
        rules=policy.policy,
        stamp=stamp,
    )
