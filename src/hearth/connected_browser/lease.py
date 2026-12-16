"""Install-scoped proof of an unexpired connection. No origins or page data on disk."""

import hashlib
import hmac
import os
import tempfile
import time
from pathlib import Path

from hearth.config.daemon_paths import paths
from hearth.system.files import open_nofollow, replace, unlink


class Ended(ValueError):
    """The previous connection is no longer eligible to resume."""


def _file() -> Path:
    return paths().install_lock.with_suffix(".browser-lease")


def remember(token: str) -> float:
    path = _file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(hashlib.sha256(token.encode()).digest())
        replace(name, path)
    finally:
        unlink(name, missing_ok=True)
    return path.stat().st_mtime


def renew() -> float:
    path = _file()
    os.utime(path, follow_symlinks=False)
    return path.stat().st_mtime


def recover(token: str, idle_s: float | None) -> float | None:
    try:
        with os.fdopen(open_nofollow(_file(), os.O_RDONLY), "rb") as record:
            last = os.fstat(record.fileno()).st_mtime
            matches = hmac.compare_digest(record.read(33), hashlib.sha256(token.encode()).digest())
    except FileNotFoundError:
        return None
    return last if matches and (idle_s is None or 0 <= time.time() - last < idle_s) else None


def forget() -> None:
    _file().unlink(missing_ok=True)


def cli_paused() -> bool:
    path = paths().lock.with_suffix(".browser-paused")
    return path.exists() or any(path.parent.glob("hearthd-????????.browser-paused"))


def set_cli_pause(paused: bool) -> None:
    path = paths().lock.with_suffix(".browser-paused")
    if paused:
        path.touch(mode=0o600)
    else:
        # Only an explicit resume clears a disconnect saved by an earlier installation.
        for older in path.parent.glob("hearthd-????????.browser-paused"):
            older.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
