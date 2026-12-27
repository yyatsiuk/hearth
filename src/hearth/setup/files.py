"""Plan and materialise the private Compose project from installed package data."""

import hashlib
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from errno import EADDRINUSE
from importlib.resources import files
from pathlib import Path

import yaml

from hearth.config import KEENABLE_ENGINE, SearchSettings
from hearth.config.policy_files import policy_document
from hearth.system.files import open_to_others, private_mode, set_mode
from hearth.system.files import replace as replace_file
from hearth.system.files import unlink as unlink_file
from hearth.system.locks import directory_lock
from hearth.system.spawn import NO_WINDOW

_DEFAULT_PORT = 8081


@dataclass(frozen=True)
class Asset:
    path: Path
    content: bytes
    action: str


@dataclass(frozen=True)
class SearchPlan:
    directory: Path
    project: str
    port: int
    assets: tuple[Asset, ...]
    create_env: bool
    create_config: bool

    @property
    def config(self) -> Path:
        return self.directory.parent / "config.toml"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def changes(self) -> tuple[str, ...]:
        lines = []
        if self.create_config:
            lines.append(f"Create {self.config}")
        if self.create_env:
            lines.append(f"Create {self.directory / '.env'} (private secret and port)")
        lines.extend(f"{a.action} {a.path}" for a in self.assets if a.action != "Keep")
        return tuple(lines)


def _port(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise ValueError("Set HEARTH_SEARXNG_PORT to an integer from 1 to 65535.")
    return int(value)


def _managed_file(path: Path) -> None:
    if path.resolve() != path or (path.exists() and not path.is_file()):
        raise ValueError(f"Move {path} aside so setup can create a regular file under HEARTH_HOME.")


def _saved_port(path: Path) -> int | None:
    _managed_file(path)
    if not path.exists():
        return None
    if open_to_others(path.stat()):
        raise ValueError(f"Run chmod 600 on {path} to keep the search secret private, then rerun.")
    lines = path.read_bytes().splitlines()
    ports = [
        line.removeprefix(b"HEARTH_SEARXNG_PORT=")
        for line in lines
        if line.startswith(b"HEARTH_SEARXNG_PORT=")
    ]
    keys = [line for line in lines if line.startswith(b"SEARXNG_SECRET=")]
    if len(keys) != 1 or not re.fullmatch(rb"SEARXNG_SECRET=[0-9a-fA-F]{64}", keys[0]):
        raise ValueError(f"Restore the private 64-hex-digit SEARXNG_SECRET in {path} and rerun.")
    if len(ports) != 1:
        raise ValueError(f"Set HEARTH_SEARXNG_PORT once in {path} and rerun.")
    return _port(ports[0].decode("ascii", errors="replace"))


def search_settings_content(disabled: tuple[str, ...]) -> bytes:
    content = files("hearth.setup").joinpath("data", "searxng", "settings.yml").read_bytes()
    # Keenable is not one of SearXNG's engines: turning it off leaves its settings as they were.
    disabled = tuple(e for e in disabled if e != KEENABLE_ENGINE)
    if disabled:
        # keep_only limits built-ins; an explicit engine definition can add one back.
        settings = yaml.safe_load(content)
        inventory = settings["use_default_settings"]["engines"]
        inventory["keep_only"] = [e for e in inventory["keep_only"] if e not in disabled]
        settings["engines"] = [e for e in settings["engines"] if e["name"] not in disabled]
        content = yaml.safe_dump(settings, sort_keys=False, allow_unicode=True).encode()
    return content


def settings_stamp(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def search_project(directory: Path) -> str:
    return "hearth-" + hashlib.sha256(os.fsencode(directory)).hexdigest()[:12]


def _asset(path: Path, content: bytes) -> Asset:
    _managed_file(path)
    if not path.exists():
        return Asset(path, content, "Create")
    return Asset(path, content, "Keep" if path.read_bytes() == content else "Refresh")


def docker_problem() -> str | None:
    engine = "Docker Desktop" if sys.platform in {"darwin", "win32"} else "Docker Engine"
    if not shutil.which("docker"):
        return f"Install and start {engine} with Docker Compose, then run hearth setup."
    for args, remedy in (
        (["docker", "compose", "version"], "Install the Docker Compose plugin"),
        (["docker", "info"], f"Start {engine}"),
    ):
        try:
            result = subprocess.run(  # noqa: S603
                args, capture_output=True, timeout=15, check=False, creationflags=NO_WINDOW
            )
        except (OSError, subprocess.TimeoutExpired):
            return f"{remedy}, then run hearth setup."
        if result.returncode:
            return f"{remedy}, then run hearth setup."
    return None


def _available_port() -> int:
    with socket.socket() as sock:
        if sys.platform == "win32":
            # Without this, a port that another program holds on all addresses looks free.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", _DEFAULT_PORT))
        except OSError as exc:
            # Windows keeps port ranges for Hyper-V and WSL and answers a bind there with
            # "access denied" instead of "in use".
            reserved = sys.platform == "win32" and isinstance(exc, PermissionError)
            if exc.errno != EADDRINUSE and not reserved:
                raise
            sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def plan_search(
    home: Path,
    requested_port: str | None,
    env_url: str | None,
    *,
    disabled_engines: tuple[str, ...] | None = None,
) -> SearchPlan:
    """Read only. Check the on-disk endpoint even when the caller's env masks it."""
    directory = home.resolve() / "search"
    env = directory / ".env"
    saved = _saved_port(env)
    config = home / "config.toml"
    port = _port(requested_port) if requested_port is not None else saved
    if port is None:
        # Preserve configured endpoints. Pick a free port only for a fresh configuration.
        port = _DEFAULT_PORT if config.exists() or env_url is not None else _available_port()
    if saved is not None and saved != port:
        raise ValueError(f"HEARTH_SEARXNG_PORT differs from {env}. Unset it or update that file.")
    expected = f"http://127.0.0.1:{port}"
    if env_url is not None and env_url.rstrip("/") != expected:
        raise ValueError(f"Unset HEARTH_SEARCH__SEARXNG_URL or set it to {expected}.")
    search = SearchSettings()
    if config.exists():
        data, _, _ = policy_document(config, "home", required=True)
        search = SearchSettings.model_validate(data.get("search", {}))
        if search.searxng_url.rstrip("/") != expected:
            raise ValueError(f"Set search.searxng_url to {expected} in {config} and rerun setup.")
    disabled = search.disabled_engines if disabled_engines is None else disabled_engines
    assets = (
        _asset(
            directory / "compose.yaml",
            files("hearth.setup").joinpath("data", "compose.yaml").read_bytes(),
        ),
        _asset(directory / "searxng/settings.yml", search_settings_content(disabled)),
    )
    return SearchPlan(
        directory,
        search_project(directory),
        port,
        assets,
        saved is None,
        not config.exists() and port != _DEFAULT_PORT,
    )


@contextmanager
def setup_lock(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, mode=private_mode(directory), exist_ok=True)
    # Serialise plan, writes and Compose under this home; leaving the block releases the lock.
    with directory_lock(directory):
        yield


def _write(path: Path, data: bytes, *, replace: bool = False) -> None:
    path.parent.mkdir(mode=private_mode(path.parent), parents=True, exist_ok=True)
    # The secret is never briefly world-readable; partial files do not survive a retry.
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            if path.suffix in {".yaml", ".yml"}:
                # The container reads this bind mount as its own unprivileged user.
                set_mode(output.fileno(), 0o644)
        if replace:
            replace_file(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        unlink_file(temporary, missing_ok=True)


def apply_plan(plan: SearchPlan) -> None:
    if plan.create_env:
        private = f"SEARXNG_SECRET={secrets.token_hex(32)}\nHEARTH_SEARXNG_PORT={plan.port}\n"
        _write(plan.directory / ".env", private.encode())
    if plan.create_config:
        _write(plan.config, f'[search]\nsearxng_url = "{plan.url}"\n'.encode())
    for asset in plan.assets:
        if asset.action != "Keep":
            _write(asset.path, asset.content, replace=asset.action == "Refresh")
