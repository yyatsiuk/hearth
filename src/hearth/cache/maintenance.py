"""Remove expired cache entries and yield to foreground writers sharing the file."""

import fcntl
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO

from hearth.config.private_files import private_directory

# A second local handle must not enter SQLite before the creating thread closes its fd.
_create_lock = threading.Lock()


def _private_opener(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def _narrow(path: Path) -> None:
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        raise OSError(f"Expected a regular cache file: {path.name}")
    if stat.S_IMODE(mode) != 0o600:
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
                with open(path, "xb", opener=_private_opener) as new:
                    os.fchmod(new.fileno(), 0o600)
            except FileExistsError:
                _narrow(path)
    for suffix in ("-wal", "-shm", ".writers", ".maintenance"):
        # SQLite removes sidecars when its last connection closes.
        with suppress(FileNotFoundError):
            _narrow(path.with_name(path.name + suffix))
    return path


def _lock_file(path: Path, suffix: str) -> IO[bytes]:
    name = path.with_name(path.name + suffix)
    try:
        return open(name, "r+b", opener=_private_opener)
    except FileNotFoundError:
        # Set the owner bits even under a restrictive umask, only on first use.
        with open(name, "ab", opener=_private_opener) as new:
            os.fchmod(new.fileno(), 0o600)
        return open(name, "r+b", opener=_private_opener)


def _exclusive(file: IO[bytes]) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def writing(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_file(path, ".writers") as file:
        # Writers share this lock. The compactor takes it only for a nonblocking probe.
        fcntl.flock(file, fcntl.LOCK_SH)
        yield


@contextmanager
def maintenance_turn(path: Path) -> Iterator[bool]:
    with _lock_file(path, ".maintenance") as file:
        yield _exclusive(file)


@contextmanager
def writer_probe(path: Path, local_busy: Callable[[], bool]) -> Iterator[Callable[[], bool]]:
    with _lock_file(path, ".writers") as file:

        def busy() -> bool:
            if local_busy() or not _exclusive(file):
                return True
            fcntl.flock(file, fcntl.LOCK_UN)
            return False

        yield busy


def expire(conn: sqlite3.Connection, now: float, busy: Callable[[], bool]) -> bool:
    # Walk rowids once without adding an expiry index to foreground writes. The scan is a
    # WAL read; only the bounded deletes hold the write lock. Recheck expiry after the scan.
    for scan, delete in (
        ("SELECT rowid FROM documents", "DELETE FROM documents WHERE rowid=? AND expires<=?"),
        ("SELECT rowid FROM searches", "DELETE FROM searches WHERE rowid=? AND expires<=?"),
    ):
        last = 0
        while not busy():
            rows = conn.execute(
                scan + " WHERE rowid>? AND expires<=? ORDER BY rowid LIMIT 32",
                (last, now),
            ).fetchall()
            if not rows:
                break
            for (rowid,) in rows:
                if busy():
                    conn.commit()
                    return False
                conn.execute(delete, (rowid, now))
            conn.commit()
            last = rows[-1][0]
        else:
            return False
    return True


def compact(
    conn: sqlite3.Connection, busy: Callable[[], bool], local_busy: Callable[[], bool]
) -> bool:
    """Interrupt VACUUM at a VM boundary when any participating process needs to write."""
    last_probe = 0.0

    def interrupt() -> bool:
        nonlocal last_probe
        if local_busy():
            return True
        now = time.monotonic()
        if now - last_probe < 0.005:
            return False
        last_probe = now
        return busy()

    if busy():
        return False
    # A database of a few large PDF inputs can be copied in under 200 VM instructions.
    # A single native instruction or filesystem flush still has to finish.
    conn.set_progress_handler(interrupt, 1)
    try:
        conn.execute("VACUUM")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            return False
        raise
    finally:
        conn.set_progress_handler(None, 0)
    return True
