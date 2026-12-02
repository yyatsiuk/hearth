"""Let all users of one cache file signal a foreground write to its compactor."""

import fcntl
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO


def _exclusive(file: IO[bytes]) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def writing(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".writers").open("ab") as file:
        # Writers share this lock. The compactor takes it only for a nonblocking probe.
        fcntl.flock(file, fcntl.LOCK_SH)
        yield


@contextmanager
def maintenance_turn(path: Path) -> Iterator[bool]:
    with path.with_name(path.name + ".maintenance").open("ab") as file:
        yield _exclusive(file)


def compact(conn: sqlite3.Connection, path: Path, local_busy: Callable[[], bool]) -> bool:
    """Interrupt VACUUM at a VM boundary when any participating process needs to write."""
    with path.with_name(path.name + ".writers").open("ab") as file:
        last_probe = 0.0

        def busy() -> bool:
            nonlocal last_probe
            if local_busy():
                return True
            now = time.monotonic()
            # Check other processes every 5 ms without a filesystem call per VM callback.
            if now - last_probe >= 0.005:
                last_probe = now
                if not _exclusive(file):
                    return True
                fcntl.flock(file, fcntl.LOCK_UN)
            return False

        if busy():
            return False
        # A database of a few large PDF inputs can be copied in under 200 VM instructions.
        # A single native instruction or filesystem flush still has to finish.
        conn.set_progress_handler(busy, 1)
        try:
            conn.execute("VACUUM")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                return False
            raise
        finally:
            conn.set_progress_handler(None, 0)
        return True
