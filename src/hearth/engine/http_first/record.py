"""Each host's record of plain reads agreeing with the browser.

Kept in the cache database, in its own table: SQLite gives an atomic read-modify-write
per host to every process that shares the hearth home (the daemon, an eval or a test
engine), the record survives a daemon restart, and `hearth cache clear` (which empties
only the page and search tables) does not reset trust that took several reads to earn.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from hearth.cache.maintenance import writing
from hearth.config import paths

log = logging.getLogger(__name__)
# Bounds the table; the hosts changed longest ago are dropped first.
MAX_HOSTS = 5_000


@dataclass(frozen=True, slots=True)
class HostRecord:
    host: str
    streak: int = 0  # agreeing comparisons in a row
    trusted: bool = False
    since_check: int = 0  # HTTP reads served since the last spot check started
    changed: float = 0.0  # when the record last changed (Unix time)

    def compared(self, agreed: bool, agreements: int, now: float) -> HostRecord:
        """A browser and a plain reading of one page were compared."""
        if not agreed:
            return replace(self, streak=0, trusted=False, since_check=0, changed=now)
        streak = self.streak + 1
        if self.trusted or streak < agreements:
            return replace(self, streak=streak, changed=now)
        return replace(self, streak=streak, trusted=True, since_check=0, changed=now)

    def unanswered(self, agreements: int, now: float) -> HostRecord:
        """A plain request brought no response, so no two readings were compared.

        A trusted host's next reads go to the browser instead of waiting for plain HTTP
        again, and one agreeing comparison restores the trust.
        """
        if not self.trusted:
            return self
        return replace(self, streak=agreements - 1, trusted=False, since_check=0, changed=now)

    def served(self, every: int, now: float, can_check: bool = True) -> tuple[HostRecord, bool]:
        """A trusted host's page was served over HTTP; True when a spot check starts.

        A check that cannot start now (the background limit is reached) stays due, so the
        next read starts it.
        """
        if not self.trusted:
            return self, False
        count = self.since_check + 1
        if count >= every and can_check:
            return replace(self, since_check=0, changed=now), True
        return replace(self, since_check=count, changed=now), False


def host_of(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    return f"{host}:{parts.port}" if parts.port else host


def same_site_host(url: str, other: str) -> bool:
    """Whether a page asked at one address and read at the other is still the asked site's page.

    A site answers under its bare name or under `www.` and sends the one to the other; any other
    subdomain can be a different site.
    """
    return host_of(url).removeprefix("www.") == host_of(other).removeprefix("www.")


class HostRecords:
    def __init__(self, path: Path | None = None, *, clock: Callable[[], float] = time.time):
        self.path = path if path is not None else paths().cache_db
        self._clock = clock
        self._lock = threading.Lock()
        # Hosts whose demotion could not be written; never trusted by this process.
        self._distrusted: set[str] = set()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS http_first_hosts ("
                "host TEXT PRIMARY KEY, streak INTEGER NOT NULL, "
                "trusted INTEGER NOT NULL CHECK (trusted IN (0, 1)), "
                "since_check INTEGER NOT NULL, changed REAL NOT NULL)"
            )
            return connection
        except BaseException:
            connection.close()
            raise

    @staticmethod
    def _row(connection: sqlite3.Connection, host: str) -> HostRecord:
        row = connection.execute(
            "SELECT streak, trusted, since_check, changed FROM http_first_hosts WHERE host = ?",
            (host,),
        ).fetchone()
        if row is None:
            return HostRecord(host)
        return HostRecord(host, int(row[0]), bool(row[1]), int(row[2]), float(row[3]))

    def _read(self, host: str) -> HostRecord:
        with self._lock, closing(self._connect()) as connection:
            return self._row(connection, host)

    def _update[T](self, host: str, change: Callable[[HostRecord], tuple[HostRecord, T]]) -> T:
        with self._lock, writing(self.path), closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                record, result = change(self._row(connection, host))
                connection.execute(
                    "INSERT OR REPLACE INTO http_first_hosts VALUES (?, ?, ?, ?, ?)",
                    (host, record.streak, int(record.trusted), record.since_check, record.changed),
                )
                connection.execute(
                    "DELETE FROM http_first_hosts WHERE host IN (SELECT host FROM "
                    "http_first_hosts ORDER BY changed DESC LIMIT -1 OFFSET ?)",
                    (MAX_HOSTS,),
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return result

    def counts(self) -> tuple[int, int]:
        """Hosts with a record, and how many of them are trusted (`hearth doctor`)."""
        with self._lock, closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(trusted), 0) FROM http_first_hosts"
            ).fetchone()
        return int(row[0]), int(row[1])

    async def get(self, url: str) -> HostRecord:
        """The host's record; an unreadable database never makes a host trusted."""
        host = host_of(url)
        try:
            record = await asyncio.to_thread(self._read, host)
        except (OSError, sqlite3.Error) as exc:
            log.warning("HTTP-first host record unreadable (%s)", type(exc).__name__)
            return HostRecord(host)
        return replace(record, trusted=False) if host in self._distrusted else record

    async def compared(self, url: str, agreed: bool, agreements: int) -> HostRecord:
        return await self._changed(
            url, lambda record: record.compared(agreed, agreements, self._clock()), agreed
        )

    async def unanswered(self, url: str, agreements: int) -> HostRecord:
        return await self._changed(
            url, lambda record: record.unanswered(agreements, self._clock()), False
        )

    async def _changed(
        self, url: str, update: Callable[[HostRecord], HostRecord], agreed: bool
    ) -> HostRecord:
        host = host_of(url)

        def change(record: HostRecord) -> tuple[HostRecord, HostRecord]:
            updated = update(record)
            return updated, updated

        try:
            updated = await asyncio.to_thread(self._update, host, change)
        except (OSError, sqlite3.Error) as exc:
            log.warning("HTTP-first host record not updated (%s)", type(exc).__name__)
            if not agreed:
                self._distrusted.add(host)
            return HostRecord(host)
        self._distrusted.discard(host)
        return updated

    async def served(self, url: str, every: int, can_check: bool = True) -> bool:
        def change(record: HostRecord) -> tuple[HostRecord, bool]:
            return record.served(every, self._clock(), can_check)

        try:
            return await asyncio.to_thread(self._update, host_of(url), change)
        except (OSError, sqlite3.Error) as exc:
            log.warning("HTTP-first host record not updated (%s)", type(exc).__name__)
            return False
