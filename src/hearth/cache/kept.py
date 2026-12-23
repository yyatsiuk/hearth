"""One cache connection kept open while an `evidence` call runs.

A page read looks in the cache several times and mostly finds nothing. Each lookup opened the
file, and closing the last connection makes SQLite put its log away and delete it: 4.0 M
processor instructions a lookup, against 0.04 M on a connection already open (2026-12-22). An
`evidence` call makes about twenty lookups in two seconds, so it keeps one connection for them
and closes it at its end. Calls that overlap share it. Writes and every other read are as before.
"""

import asyncio
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager


class KeptConnection:
    def __init__(self, connect: Callable[[], sqlite3.Connection], lock: threading.Lock) -> None:
        """`connect` opens a connection any thread may use; `lock` is the cache's own."""
        self._connect, self._lock = connect, lock
        self._calls = 0
        self._kept: sqlite3.Connection | None = None

    @contextmanager
    def during(self) -> Iterator[None]:
        """Keep the connection of the first lookup until the last such block ends."""
        self._calls += 1
        try:
            yield
        finally:
            self._calls -= 1
            if not self._calls:
                # Closing can write the log back to the file: not on the event loop.
                asyncio.get_running_loop().run_in_executor(None, self._let_go)

    @contextmanager
    def lookup(self) -> Iterator[sqlite3.Connection]:
        """A connection for one lookup; the caller holds the cache's lock."""
        if not self._calls:
            with closing(self._connect()) as conn:
                yield conn
            return
        if self._kept is None:
            self._kept = self._connect()
        try:
            yield self._kept
        except sqlite3.DatabaseError:
            self._close()  # the next lookup opens the file anew
            raise

    def _let_go(self) -> None:
        with self._lock:
            if not self._calls:
                self._close()

    def _close(self) -> None:
        kept, self._kept = self._kept, None
        if kept is not None:
            kept.close()

    def close(self) -> None:
        with self._lock:
            self._close()
