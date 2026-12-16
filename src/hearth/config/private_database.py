"""Owner-only creation of SQLite databases and their sidecar files."""

import stat
import sys
import threading
from contextlib import suppress
from pathlib import Path

from hearth.config.private_files import private_directory
from hearth.system.files import make_private, open_nofollow

# A second local handle must not enter SQLite before the creating thread closes its fd.
_create_lock = threading.Lock()


def database_opener(path: str, flags: int) -> int:
    return open_nofollow(path, flags, 0o600)


def _narrow(path: Path) -> None:
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        raise OSError(f"Expected a regular cache file: {path.name}")
    if sys.platform != "win32" and stat.S_IMODE(mode) != 0o600:  # Windows modes are invented
        # Closing a raw descriptor to a live database can drop SQLite's POSIX locks.
        path.chmod(0o600, follow_symlinks=False)


def private_database(path: Path) -> Path:
    """Before any SQLite user connects, set the main file mode its WAL and SHM inherit."""
    private_directory(path.parent)
    with _create_lock:
        try:
            _narrow(path)
        except FileNotFoundError:
            try:
                with open(path, "xb", opener=database_opener) as new:
                    make_private(new.fileno())
            except FileExistsError:
                _narrow(path)
    for suffix in ("-wal", "-shm", ".writers", ".maintenance"):
        # SQLite removes sidecars when its last connection closes.
        with suppress(FileNotFoundError):
            _narrow(path.with_name(path.name + suffix))
    return path
