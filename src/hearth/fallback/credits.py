"""Durable monthly reservations for paid provider calls."""

import asyncio
import fcntl
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from hearth.cache.maintenance import writing
from hearth.config import paths
from hearth.config.private_files import private_directory
from hearth.fallback.dispatch_gate import DispatchGate, DispatchGateError
from hearth.policy.throttle import retry_after_seconds

logger = logging.getLogger(__name__)
_START_INTERVAL_S = 7.5  # Provider allowance: at most eight request starts per minute.
_OWNERS: dict[Path, int] = {}
_OWNERS_LOCK = threading.Lock()


class CreditLedgerError(RuntimeError):
    """Accounting is unavailable; callers must never treat this as zero spend."""


@dataclass(frozen=True)
class CreditReservation:
    id: str
    month: str
    credits: int


@dataclass(frozen=True)
class CreditUsage:
    month: str
    used: int
    reserved: int
    uncertain: int
    calls: int
    recovered: int = 0
    measured_calls: int = 0
    measured_credits: int = 0
    unresolved_measured: int = 0


@dataclass(frozen=True)
class CreditDispatch:
    authorize: Callable[[int], Awaitable[CreditReservation | None]]
    started: Callable[[], Awaitable[None]]


class CreditLedger:
    def __init__(
        self,
        path: Path | None = None,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.path = path if path is not None else paths().cache_db
        self._clock, self._sleep = clock, sleep
        resolved = self.path.resolve()
        self._owner_directory = resolved.with_name(resolved.name + ".firecrawl-reservations")

    def _owner_path(self, identifier: str) -> Path | None:
        if len(identifier) != 32 or any(char not in "0123456789abcdef" for char in identifier):
            return None  # Legacy or invalid IDs cannot identify a live reservation owner.
        return self._owner_directory / identifier

    def _hold_owner(self, identifier: str) -> None:
        path = self._owner_path(identifier)
        assert path is not None
        private_directory(path.parent)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with _OWNERS_LOCK:
                _OWNERS[path] = descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def _release_owner(self, identifier: str) -> None:
        path = self._owner_path(identifier)
        if path is None:
            return
        with _OWNERS_LOCK:
            descriptor = _OWNERS.pop(path, None)
        if descriptor is not None:
            os.close(descriptor)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # Closing the descriptor already released ownership; cleanup is best effort.
                logger.warning("Fallback reservation lock cleanup failed")

    def _owner_alive(self, identifier: str) -> bool:
        path = self._owner_path(identifier)
        if path is None:
            return False
        with _OWNERS_LOCK:
            if path in _OWNERS:
                return True
        try:
            descriptor = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            return False
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False
        finally:
            os.close(descriptor)

    def _reconcile(self, connection: sqlite3.Connection, month: str) -> None:
        # Locks are empty: charges stay in SQLite, and process exit releases ownership.
        pending = connection.execute(
            "SELECT id FROM firecrawl_credit_calls WHERE month = ? AND state = 'pending'",
            (month,),
        ).fetchall()
        abandoned = [(row[0],) for row in pending if not self._owner_alive(str(row[0]))]
        connection.executemany(
            "UPDATE firecrawl_credit_calls SET state = 'unknown' WHERE id = ?", abandoned
        )

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            self._enable_wal(connection)
            connection.execute(
                "CREATE TABLE IF NOT EXISTS firecrawl_credit_calls ("
                "id TEXT PRIMARY KEY, month TEXT NOT NULL, estimate INTEGER NOT NULL, "
                "reported INTEGER, state TEXT NOT NULL, created REAL NOT NULL, "
                "CHECK (estimate > 0), CHECK (reported IS NULL OR reported >= 0), "
                "CHECK (state IN ('pending', 'unknown', 'settled')))"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS firecrawl_credit_month ON firecrawl_credit_calls(month)"
            )
            # Outcome and direct charge can arrive separately; old calls have neither recorded.
            connection.execute(
                "CREATE TABLE IF NOT EXISTS firecrawl_credit_outcomes ("
                "id TEXT PRIMARY KEY REFERENCES firecrawl_credit_calls(id), "
                "recovered INTEGER CHECK (recovered IN (0, 1)), "
                "attributed INTEGER NOT NULL CHECK (attributed IN (0, 1)))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS firecrawl_credit_pacing "
                "(id INTEGER PRIMARY KEY CHECK (id = 1), next_start REAL NOT NULL)"
            )
            connection.execute("INSERT OR IGNORE INTO firecrawl_credit_pacing VALUES (1, 0)")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS firecrawl_credit_dispatch "
                "(id INTEGER PRIMARY KEY CHECK (id = 1), next_start REAL NOT NULL, pending TEXT)"
            )
            connection.execute(
                "INSERT OR IGNORE INTO firecrawl_credit_dispatch VALUES (1, 0, NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS firecrawl_credit_cooldown "
                "(id INTEGER PRIMARY KEY CHECK (id = 1), ready_at REAL NOT NULL)"
            )
            connection.execute("INSERT OR IGNORE INTO firecrawl_credit_cooldown VALUES (1, 0)")
            return connection
        except BaseException:
            connection.close()
            raise

    @staticmethod
    def _enable_wal(connection: sqlite3.Connection) -> None:
        deadline = time.monotonic() + 10
        while True:
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                    raise
                # Simultaneous journal upgrades can bypass SQLite's configured busy timeout.
                time.sleep(0.01)

    @staticmethod
    def _usage(connection: sqlite3.Connection, month: str) -> CreditUsage:
        row = connection.execute(
            "SELECT COALESCE(SUM(reported), 0), "
            "COALESCE(SUM(CASE WHEN state != 'settled' THEN estimate ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN state = 'unknown' THEN 1 ELSE 0 END), 0), COUNT(*), "
            "COALESCE(SUM(recovered), 0), COUNT(recovered), "
            "COALESCE(SUM(reported) FILTER (WHERE recovered IS NOT NULL "
            "AND attributed = 1), 0), COUNT(recovered) FILTER (WHERE attributed = 0) "
            "FROM firecrawl_credit_calls LEFT JOIN firecrawl_credit_outcomes USING (id) "
            "WHERE month = ?",
            (month,),
        ).fetchone()
        assert row is not None
        return CreditUsage(month, *(int(value) for value in row))

    def _attempt(self, cap: int, credits: int) -> CreditReservation | float | None:
        with writing(self.path), closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            now = self._clock()
            month = datetime.fromtimestamp(now, UTC).strftime("%Y-%m")
            self._reconcile(connection, month)
            usage = self._usage(connection, month)
            if usage.used + usage.reserved + credits > cap:
                return None
            row = connection.execute(
                "SELECT next_start FROM firecrawl_credit_pacing WHERE id = 1"
            ).fetchone()
            assert row is not None
            if (delay := float(row[0]) - now) > 0:
                return delay
            return self._publish(connection, month, credits, now)

    def _publish(
        self, connection: sqlite3.Connection, month: str, credits: int, now: float
    ) -> CreditReservation:
        reservation = CreditReservation(uuid.uuid4().hex, month, credits)
        self._hold_owner(reservation.id)
        try:
            connection.execute(
                "INSERT INTO firecrawl_credit_calls VALUES (?, ?, ?, NULL, 'pending', ?)",
                (reservation.id, month, credits, now),
            )
            connection.execute(
                "UPDATE firecrawl_credit_pacing SET next_start = ? WHERE id = 1",
                (now + _START_INTERVAL_S,),
            )
            connection.commit()
            return reservation
        except BaseException:
            self._release_owner(reservation.id)
            raise

    async def reserve(self, cap: int, *, credits: int = 1) -> CreditReservation | None:
        if type(cap) is not int or type(credits) is not int or cap < 0 or not 0 < credits < 2**63:
            raise ValueError("Invalid credit reservation limits")
        try:
            while True:
                attempt = asyncio.create_task(asyncio.to_thread(self._attempt, cap, credits))
                try:
                    result = await asyncio.shield(attempt)
                except asyncio.CancelledError:
                    try:
                        result = await attempt
                        if isinstance(result, CreditReservation):
                            await asyncio.shield(self.finish(result, None))
                    except (sqlite3.Error, OSError, CreditLedgerError):
                        logger.warning("Cancelled fallback reservation could not be reconciled")
                    raise
                if not isinstance(result, float):
                    return result
                await self._sleep(result)
        except (sqlite3.Error, OSError):
            logger.warning("Fallback credit reservation refused: ledger unavailable")
            return None

    def _authorize(self, reservation: CreditReservation, cap: int) -> CreditReservation | None:
        with writing(self.path), closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            month = datetime.fromtimestamp(self._clock(), UTC).strftime("%Y-%m")
            self._reconcile(connection, month)
            row = connection.execute(
                "SELECT month, estimate, state FROM firecrawl_credit_calls WHERE id = ?",
                (reservation.id,),
            ).fetchone()
            if row is None or row[2] != "pending" or not self._owner_alive(reservation.id):
                return None
            usage = self._usage(connection, month)
            estimate = int(row[1])
            addition = 0 if row[0] == month else estimate
            if usage.used + usage.reserved + addition > cap:
                return None
            connection.execute(
                "UPDATE firecrawl_credit_calls SET month = ? WHERE id = ?",
                (month, reservation.id),
            )
            return CreditReservation(reservation.id, month, estimate)

    @asynccontextmanager
    async def dispatch(self, reservation: CreditReservation) -> AsyncIterator[CreditDispatch]:
        async def authorize(cap: int) -> CreditReservation | None:
            if type(cap) is not int or cap < 0:
                raise ValueError("Invalid credit reservation limits")
            try:
                await self.wait_ready()
                return await asyncio.to_thread(self._authorize, reservation, cap)
            except (sqlite3.Error, OSError):
                logger.warning("Fallback dispatch authorization failed: ledger unavailable")
                raise CreditLedgerError("Credit ledger unavailable") from None

        gate = DispatchGate(
            self._owner_directory / "dispatch", self._connect, self._clock, self._sleep
        )
        try:
            async with gate.slot() as started:
                yield CreditDispatch(authorize, started)
        except DispatchGateError:
            logger.warning("Fallback dispatch pacing failed: ledger unavailable")
            raise CreditLedgerError("Credit ledger unavailable") from None

    def _cooldown_delay(self) -> float:
        with writing(self.path), closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT ready_at FROM firecrawl_credit_cooldown WHERE id = 1"
            ).fetchone()
            assert row is not None
            return max(0, float(row[0]) - self._clock())

    async def wait_ready(self) -> None:
        try:
            while delay := await asyncio.to_thread(self._cooldown_delay):
                await self._sleep(delay)
        except (sqlite3.Error, OSError):
            raise CreditLedgerError("Credit ledger unavailable") from None

    def _defer(self, value: str) -> None:
        now = self._clock()
        delay = retry_after_seconds(value, now=datetime.fromtimestamp(now, UTC))
        with writing(self.path), closing(self._connect()) as connection, connection:
            connection.execute(
                "UPDATE firecrawl_credit_cooldown SET ready_at = MAX(ready_at, ?) WHERE id = 1",
                (now + delay,),
            )

    async def defer(self, retry_after: str | None) -> None:
        if not retry_after:
            return
        try:
            await asyncio.to_thread(self._defer, retry_after)
        except (sqlite3.Error, OSError):
            logger.warning("Fallback Retry-After could not be recorded")
            raise CreditLedgerError("Credit ledger unavailable") from None

    def _finish(
        self,
        reservation: CreditReservation,
        reported: int | None,
        recovered: bool | None,
        attributed: bool,
    ) -> None:
        with writing(self.path), closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT state FROM firecrawl_credit_calls WHERE id = ?",
                (reservation.id,),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown credit reservation")
            direct_charge = row[0] != "settled" and reported is not None and attributed
            if row[0] != "settled":
                connection.execute(
                    "UPDATE firecrawl_credit_calls SET state = ?, reported = ? WHERE id = ?",
                    ("unknown" if reported is None else "settled", reported, reservation.id),
                )
            if recovered is not None or direct_charge:
                # Retried finishes can supply missing evidence, never relabel a settled charge.
                connection.execute(
                    "INSERT INTO firecrawl_credit_outcomes (id, recovered, attributed) "
                    "VALUES (?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                    "recovered = COALESCE(recovered, excluded.recovered), "
                    "attributed = MAX(attributed, excluded.attributed)",
                    (reservation.id, recovered, direct_charge),
                )

    async def finish(
        self,
        reservation: CreditReservation,
        reported: int | None,
        *,
        recovered: bool | None = None,
        attributed: bool = True,
    ) -> None:
        if reported is not None and (type(reported) is not int or not 0 <= reported < 2**63):
            raise ValueError("Invalid reported credit usage")
        if recovered is not None and type(recovered) is not bool:
            raise ValueError("Invalid recovery outcome")
        if type(attributed) is not bool:
            raise ValueError("Invalid credit attribution")
        try:
            await asyncio.to_thread(self._settle, reservation, reported, recovered, attributed)
        except (sqlite3.Error, OSError):
            logger.warning("Fallback credit settlement failed: ledger unavailable")
            raise CreditLedgerError("Credit ledger unavailable") from None

    def _settle(
        self,
        reservation: CreditReservation,
        reported: int | None,
        recovered: bool | None,
        attributed: bool,
    ) -> None:
        try:
            self._finish(reservation, reported, recovered, attributed)
        finally:
            # Even when SQLite is unavailable, another process can identify the unresolved call.
            self._release_owner(reservation.id)

    def _read_usage(self) -> CreditUsage:
        with writing(self.path), closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            month = datetime.fromtimestamp(self._clock(), UTC).strftime("%Y-%m")
            self._reconcile(connection, month)
            return self._usage(connection, month)

    async def usage(self) -> CreditUsage:
        try:
            return await asyncio.to_thread(self._read_usage)
        except (sqlite3.Error, OSError):
            logger.warning("Fallback credit usage unavailable")
            raise CreditLedgerError("Credit ledger unavailable") from None
