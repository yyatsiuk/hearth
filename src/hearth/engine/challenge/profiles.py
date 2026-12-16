"""Single-writer recovery profiles; only cookies survive between owned launches."""

import errno
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from hearth.system import files
from hearth.system.locks import lock, try_lock, unlock

LIFETIME_S = 7 * 24 * 3600
PROFILE_LIMIT = 24
COOKIE_LIMIT = 10 * 1024 * 1024
_COOKIE_FILES = {"Cookies", "Cookies-journal", "Cookies-wal", "Cookies-shm"}
_METADATA = {"hearth-profile.json", "hearth-owner.json"}
_STATE = "Local State"
log = logging.getLogger(__name__)


def profile_key(host: str, route: str, browser: str) -> str:
    return hashlib.sha256(json.dumps([host, route, browser]).encode()).hexdigest()


def _remove(path: Path) -> None:
    for attempt in range(30):
        try:
            if path.is_dir() and not files.is_link(path):
                files.remove_tree(path)
            else:
                files.unlink(path, missing_ok=True)
            return
        except FileNotFoundError:
            if not path.exists():
                return
            # Python 3.12 rmtree also raises when a child disappears during traversal.
            if attempt == 29:
                raise
        except OSError as error:
            # Chrome's network-service child can finish writing after its main PID exits;
            # on Windows what it still holds fails with PermissionError, which `files` waits out.
            if error.errno != errno.ENOTEMPTY or attempt == 29:
                raise
            time.sleep(0.1)


def reusable_profile(path: Path) -> bool:
    try:
        record = json.loads((path / "hearth-profile.json").read_text(encoding="utf-8"))
        return bool(
            record["version"] == 1
            and record.get("accepted") is True
            and 0 <= time.time() - record["created"] < LIFETIME_S
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _write_metadata(path: Path, *, created: float, accepted: bool) -> None:
    descriptor, name = tempfile.mkstemp(dir=path, prefix="hearth-profile-")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "created": created, "accepted": accepted}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        files.replace(temporary, path / "hearth-profile.json")
    finally:
        temporary.unlink(missing_ok=True)


def _keep_cookie_key(path: Path) -> None:
    """Reduce Chrome's `Local State` to the key it wrote there.

    Chrome on Windows encrypts its cookies with that key, which only this user's account can
    open. Without it the next Chrome drops every cookie.
    """
    try:
        key = json.loads(path.read_text(encoding="utf-8"))["os_crypt"]
    except (ValueError, KeyError, TypeError):
        _remove(path)
    else:
        path.write_text(json.dumps({"os_crypt": key}), encoding="utf-8")


def prune_profile(
    path: Path, *, max_bytes: int = COOKIE_LIMIT, platform: str = sys.platform
) -> bool:
    """Drop workers, caches and preferences after verified Chrome shutdown.

    An allowlist also drops state added by future Chrome versions. Cookie locations
    vary by platform; a missing store simply means the next read starts without it.
    """
    total = 0

    def prune(directory: Path, relative: str = "") -> None:
        nonlocal total
        for entry in directory.iterdir():
            name = f"{relative}/{entry.name}".lstrip("/")
            if entry.is_symlink():
                entry.unlink(missing_ok=True)
            elif name in {"Default", "Default/Network"} and entry.is_dir():
                prune(entry, name)
            elif (
                relative in {"Default", "Default/Network"} and entry.name in _COOKIE_FILES
            ) and entry.is_file():
                try:
                    total += entry.stat().st_size
                except FileNotFoundError:
                    continue  # A transient SQLite journal was removed during shutdown.
            elif not relative and entry.name in _METADATA and entry.is_file():
                continue
            elif platform == "win32" and name == _STATE and entry.is_file():
                _keep_cookie_key(entry)
            else:
                _remove(entry)

    try:
        prune(path)
        return total <= max_bytes
    except OSError as error:
        log.warning("Recovery profile pruning failed (%s)", type(error).__name__)
        return False


class ProfileLease:
    """An owned filesystem resource; prepare only after stopping any old Chrome."""

    def __init__(self, path: Path, kind: str, lock: BinaryIO | None) -> None:
        self.path, self.kind, self.lock = path, kind, lock
        self.accepted = False
        self.created = time.time()

    @property
    def kept(self) -> bool:
        return self.lock is not None

    def prepare(self) -> None:
        if not self.kept:
            return
        metadata = self.path / "hearth-profile.json"
        valid = reusable_profile(self.path)
        if not valid or not prune_profile(self.path):
            if not self.discard():
                raise RuntimeError("Unaccepted recovery profile could not be removed")
            self.path.mkdir(mode=files.private_mode(self.path))
            self.created = time.time()
            self.kind = "kept_new"
        else:
            self.created = json.loads(metadata.read_text(encoding="utf-8"))["created"]
            self.kind = "warm"
        # A killed owner or failed cleanup must never resurrect this attempt's cookies.
        _write_metadata(self.path, created=self.created, accepted=False)
        self.path.chmod(0o700)

    def discard(self) -> bool:
        try:
            files.unlink(self.path / "hearth-profile.json", missing_ok=True)
            _remove(self.path)
            return True
        except OSError as error:
            log.warning("Recovery profile removal failed (%s)", type(error).__name__)
            return False

    def finish(self) -> None:
        if not self.kept:
            return
        try:
            if self.accepted and prune_profile(self.path):
                _write_metadata(self.path, created=self.created, accepted=True)
            else:
                self.discard()
        except OSError as error:
            # Keep the completed document; the durable unaccepted marker forces reset.
            log.warning("Recovery profile retention failed (%s)", type(error).__name__)


@contextmanager
def lock_profile(path: Path) -> Iterator[BinaryIO | None]:
    """Never unlink these locks: another process may already hold the same inode."""
    with path.open("a+b") as handle:
        if not try_lock(handle):
            yield None
        else:
            try:
                yield handle
            finally:
                unlock(handle)


@contextmanager
def _fresh(root: Path, kind: str) -> Iterator[ProfileLease]:
    path = Path(tempfile.mkdtemp(dir=root, prefix="hearth-recovery-"))
    try:
        yield ProfileLease(path, kind, None)
    finally:
        try:
            _remove(path)
        except OSError as error:
            if sys.platform != "win32":
                raise
            # What Chrome still holds must not fail the read. `remove_dead_profiles` takes the
            # folder at the next start.
            log.warning("Recovery profile removal failed (%s)", type(error).__name__)


@contextmanager
def acquire_profile(
    root: Path, key: str | None, *, limit: int = PROFILE_LIMIT
) -> Iterator[ProfileLease]:
    root.mkdir(parents=True, exist_ok=True)
    if key is None:
        with _fresh(root, "fresh") as lease:
            yield lease
        return
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("Invalid recovery profile key")
    path = root / f"hearth-keep-{key}"
    with lock_profile(root / f"hearth-keep-{key}.lock") as handle:
        if handle is None:
            with _fresh(root, "fresh_busy") as lease:
                yield lease
            return
        # Serialize allocation only, never the browser read; cap disk-backed profiles.
        with (root / "hearth-keep-allocation.lock").open("a+b") as allocation:
            lock(allocation)
            if path.is_symlink():
                raise ValueError("Recovery profile must not be a symlink")
            existed = path.exists()
            full = not existed and sum(p.is_dir() for p in root.glob("hearth-keep-*")) >= limit
            if not full:
                path.mkdir(mode=files.private_mode(path), exist_ok=True)
        if full:
            with _fresh(root, "fresh_capacity") as lease:
                yield lease
        else:
            yield ProfileLease(path, "warm" if existed else "kept_new", handle)
