"""Paid requests share durable caps, uncertainty, and pacing across ledger instances."""

import asyncio
import multiprocessing
import sqlite3
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from multiprocessing.synchronize import Event
from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache
from hearth.fallback.credits import CreditLedger, CreditLedgerError


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 15, tzinfo=UTC).timestamp()
        self.waits: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


async def test_reservations_and_actual_charges_survive_other_instances_and_cache_clear(
    tmp_path: Path,
) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    first = CreditLedger(path, clock=clock, sleep=clock.sleep)
    second = CreditLedger(path, clock=clock, sleep=clock.sleep)
    reservation = await first.reserve(3, credits=2)
    assert reservation is not None
    assert (await second.usage()).reserved == 2
    assert await second.reserve(3, credits=2) is None
    await second.finish(reservation, 3)
    await first.finish(reservation, 3)
    await SQLiteCache(path).clear()
    usage = await first.usage()
    assert (usage.month, usage.used, usage.reserved, usage.uncertain, usage.calls) == (
        "2026-11",
        3,
        0,
        0,
        1,
    )
    assert await second.reserve(3) is None


async def test_atomic_reservations_cannot_overbook_cap_across_instances(tmp_path: Path) -> None:
    clock = Clock()
    ledgers = [
        CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep) for _ in range(8)
    ]
    reservations = await asyncio.gather(*(ledger.reserve(3) for ledger in ledgers))
    assert sum(reservation is not None for reservation in reservations) == 3
    usage = await ledgers[0].usage()
    assert (usage.used, usage.reserved, usage.calls) == (0, 3, 3)
    await asyncio.gather(
        *(
            ledger.finish(reservation, 1)
            for ledger, reservation in zip(ledgers, reservations, strict=True)
            if reservation is not None
        )
    )
    usage = await ledgers[-1].usage()
    assert (usage.used, usage.reserved, usage.calls) == (3, 0, 3)


async def test_pacing_wait_is_outside_db_lock_and_shared_across_instances(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    first = CreditLedger(path, clock=clock, sleep=clock.sleep)
    second = CreditLedger(path, clock=clock, sleep=clock.sleep)
    reservation = await first.reserve(10)
    assert reservation is not None

    async def observed_sleep(seconds: float) -> None:
        # A transaction held across sleep would prevent this separate connection settling.
        async with asyncio.timeout(1):
            await first.finish(reservation, 1)
        await clock.sleep(seconds)

    second = CreditLedger(path, clock=clock, sleep=observed_sleep)
    assert await second.reserve(10) is not None
    assert clock.waits == [7.5]
    assert (await first.usage()).used == 1


async def test_unknown_charge_counts_toward_cap_without_discarding_reservation(
    tmp_path: Path,
) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep)
    reservation = await ledger.reserve(200, credits=2)
    assert reservation is not None
    await ledger.finish(reservation, None)
    await ledger.finish(reservation, None)
    usage = await ledger.usage()
    assert (usage.used, usage.reserved, usage.uncertain, usage.calls) == (0, 2, 1, 1)
    assert await ledger.reserve(2) is None
    following = await ledger.reserve(3)
    assert following is not None
    assert await ledger.reserve(3) is None
    await ledger.finish(following, 0)
    # A later authoritative charge can reconcile the unknown outcome, without another call.
    await ledger.finish(reservation, 4)
    await ledger.finish(reservation, None)
    assert (await ledger.usage()).used == 4
    assert (await ledger.usage()).uncertain == 0


async def test_oversize_reported_charge_is_recorded_and_month_rollover_is_utc(
    tmp_path: Path,
) -> None:
    clock = Clock()
    clock.now = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC).timestamp()
    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep)
    reservation = await ledger.reserve(2)
    assert reservation is not None
    await ledger.finish(reservation, 9)
    assert (await ledger.usage()).used == 9
    assert await ledger.reserve(2) is None
    clock.now += 1
    assert (await ledger.usage()).month == "2026-12"
    assert (await ledger.usage()).used == 0
    assert await ledger.reserve(2) is not None
    assert clock.waits == [6.5]  # Provider pacing does not reset at midnight.
    await ledger.finish(reservation, 9)
    assert (await ledger.usage()).used == 0


async def test_cancelling_a_pacing_wait_does_not_create_a_paid_call(tmp_path: Path) -> None:
    clock = Clock()
    waiting = asyncio.Event()

    async def sleep(seconds: float) -> None:
        waiting.set()
        await asyncio.Event().wait()

    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=sleep)
    assert await ledger.reserve(5) is not None
    pending = asyncio.create_task(ledger.reserve(5))
    await waiting.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    usage = await ledger.usage()
    assert (usage.used, usage.reserved, usage.calls) == (0, 1, 1)


def _reserve_in_process(path: str) -> bool:
    return asyncio.run(CreditLedger(Path(path)).reserve(1)) is not None


async def test_cap_is_atomic_across_processes(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    with ProcessPoolExecutor(
        max_workers=3, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        loop = asyncio.get_running_loop()
        granted = await asyncio.gather(
            *(loop.run_in_executor(pool, _reserve_in_process, str(path)) for _ in range(3))
        )
    assert sum(granted) == 1
    assert (await CreditLedger(path).usage()).reserved == 1


@pytest.mark.parametrize("database_failure", [False, True])
async def test_cancelled_reservation_does_not_lose_its_committed_state_or_cancellation(
    database_failure: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep)
    original = ledger._attempt
    entered, release = threading.Event(), threading.Event()

    def paused(cap: int, credits: int):
        result = original(cap, credits) if not database_failure else None
        entered.set()
        assert release.wait(2)
        if database_failure:
            raise sqlite3.OperationalError("synthetic database failure")
        return result

    monkeypatch.setattr(ledger, "_attempt", paused)
    pending = asyncio.create_task(ledger.reserve(5))
    assert await asyncio.to_thread(entered.wait, 2)
    pending.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    usage = await ledger.usage()
    assert (usage.reserved, usage.uncertain) == ((0, 0) if database_failure else (1, 1))
    assert (usage.measured_calls, usage.unresolved_measured) == (0, 0)
    if not database_failure:
        assert await ledger.reserve(1) is None
        following = await ledger.reserve(2)
        assert following is not None
        await ledger.finish(following, 0)


async def test_unavailable_accounting_is_not_reported_as_zero_usage(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    path.write_text("synthetic broken database", encoding="utf-8")
    ledger = CreditLedger(path)
    assert await ledger.reserve(200) is None
    with pytest.raises(CreditLedgerError, match="Credit ledger unavailable"):
        await ledger.usage()


async def test_first_use_retries_transient_wal_initialization_contention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_connect = sqlite3.connect
    attempts = 0

    class BusyConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            nonlocal attempts
            if sql == "PRAGMA journal_mode=WAL":
                attempts += 1
                if attempts == 1:
                    # Concurrent WAL initialization can return BUSY despite busy_timeout.
                    error = sqlite3.OperationalError("database is locked")
                    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                    raise error
            return super().execute(sql, parameters)

    def connect(*args, **kwargs):
        return original_connect(*args, **kwargs, factory=BusyConnection)

    monkeypatch.setattr(sqlite3, "connect", connect)
    ledger = CreditLedger(tmp_path / "cache.db")
    reservation = await ledger.reserve(1)
    assert reservation is not None
    await ledger.finish(reservation, 1)
    assert (await ledger.usage()).used == 1
    assert attempts >= 2


async def test_failed_settlement_retains_estimate_after_storage_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    ledger = CreditLedger(path, clock=clock, sleep=clock.sleep)
    reservation = await ledger.reserve(10)
    assert reservation is not None

    def unavailable() -> sqlite3.Connection:
        raise sqlite3.OperationalError("synthetic transient storage failure")

    monkeypatch.setattr(ledger, "_connect", unavailable)
    with pytest.raises(CreditLedgerError):
        await ledger.finish(reservation, 3)
    recovered = CreditLedger(path, clock=clock, sleep=clock.sleep)
    usage = await recovered.usage()
    assert (usage.used, usage.reserved, usage.uncertain) == (0, 1, 1)
    assert await recovered.reserve(1) is None
    following = await recovered.reserve(2)
    assert following is not None
    await recovered.finish(following, 0)
    await recovered.finish(reservation, 3)
    assert (await recovered.usage()).used == 3


def _hold_in_process(path: str, ready: Event, release: Event) -> None:
    assert asyncio.run(CreditLedger(Path(path)).reserve(3)) is not None
    ready.set()
    assert release.wait(5)


async def test_live_process_reservations_work_but_exited_owners_become_uncertain(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cache.db"
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    process = context.Process(target=_hold_in_process, args=(str(path), ready, release))
    process.start()
    try:
        assert await asyncio.to_thread(ready.wait, 3)
        clock = Clock()
        clock.now = time.time() + 8
        ledger = CreditLedger(path, clock=clock, sleep=clock.sleep)
        own = await ledger.reserve(3)
        assert own is not None
        assert (await ledger.usage()).uncertain == 0
    finally:
        release.set()
        await asyncio.to_thread(process.join, 3)
    assert process.exitcode == 0
    usage = await ledger.usage()
    assert (usage.reserved, usage.uncertain, usage.calls) == (2, 1, 2)
    following = await ledger.reserve(3)
    assert following is not None
    assert await ledger.reserve(3) is None
    await ledger.finish(following, 0)
    await ledger.finish(own, 1)
    assert (await ledger.usage()).used == 1


async def test_legacy_pending_rows_without_owners_are_conservatively_migrated(
    tmp_path: Path,
) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE firecrawl_credit_calls (id TEXT PRIMARY KEY, month TEXT NOT NULL, "
            "estimate INTEGER NOT NULL, reported INTEGER, "
            "state TEXT NOT NULL, created REAL NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO firecrawl_credit_calls VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("a" * 32, "2026-11", 1, None, "pending", clock()),
                ("b" * 32, "2026-11", 1, 5, "settled", clock()),
            ],
        )
    ledger = CreditLedger(path, clock=clock, sleep=clock.sleep)
    usage = await ledger.usage()
    assert (usage.used, usage.reserved, usage.uncertain, usage.calls) == (5, 1, 1, 2)
    assert (usage.recovered, usage.measured_calls, usage.measured_credits) == (0, 0, 0)
    assert usage.unresolved_measured == 0
    assert await ledger.reserve(6) is None
    following = await ledger.reserve(7)
    assert following is not None
    assert await ledger.reserve(7) is None
    await ledger.finish(following, 0)


async def test_recovery_measurement_counts_only_observed_outcomes_and_preserves_charge(
    tmp_path: Path,
) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    ledger = CreditLedger(path, clock=clock, sleep=clock.sleep)
    for cost, recovered in [(3, True), (2, False), (0, False), (7, None)]:
        reservation = await ledger.reserve(30)
        assert reservation is not None
        await ledger.finish(reservation, cost, recovered=recovered)

    # Two workers retrying the same finish cannot change a known outcome or charge.
    last = await ledger.reserve(30)
    assert last is not None
    await ledger.finish(last, 4, recovered=True)
    await ledger.finish(last, 10, recovered=False)
    await SQLiteCache(path).clear()
    usage = await CreditLedger(path, clock=clock).usage()
    assert (usage.calls, usage.used) == (5, 16)
    assert (usage.recovered, usage.measured_calls, usage.measured_credits) == (2, 4, 9)
    assert usage.unresolved_measured == 0


async def test_unknown_charge_keeps_outcome_until_reconciled_in_its_billing_month(
    tmp_path: Path,
) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep)
    reservation = await ledger.reserve(8)
    assert reservation is not None
    await ledger.finish(reservation, None, recovered=True)
    await ledger.finish(reservation, None)
    usage = await ledger.usage()
    assert (usage.reserved, usage.unresolved_measured, usage.recovered, usage.measured_calls) == (
        1,
        1,
        1,
        1,
    )
    assert usage.measured_credits == 0
    november = clock.now
    clock.now = datetime(2026, 12, 1, tzinfo=UTC).timestamp()
    await ledger.finish(reservation, 5)
    december = await ledger.usage()
    assert (december.recovered, december.measured_calls, december.measured_credits) == (0, 0, 0)
    clock.now = november
    usage = await ledger.usage()
    assert (usage.used, usage.unresolved_measured, usage.recovered, usage.measured_calls) == (
        5,
        0,
        1,
        1,
    )
    assert usage.measured_credits == 5


async def test_outcome_write_failure_cannot_commit_the_charge_alone(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    ledger = CreditLedger(path)
    reservation = await ledger.reserve(1)
    assert reservation is not None
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TRIGGER fail_outcomes BEFORE INSERT ON firecrawl_credit_outcomes "
            "BEGIN SELECT RAISE(ABORT, 'synthetic outcome write failure'); END"
        )
    with pytest.raises(CreditLedgerError):
        await ledger.finish(reservation, 3, recovered=True)
    usage = await ledger.usage()
    assert (usage.used, usage.reserved, usage.measured_calls) == (0, 1, 0)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TRIGGER fail_outcomes")
    await ledger.finish(reservation, 3, recovered=True)
    usage = await ledger.usage()
    assert (usage.used, usage.reserved, usage.measured_credits, usage.recovered) == (3, 0, 3, 1)


async def test_team_balance_settlement_caps_spend_without_attributing_it_to_the_call(
    tmp_path: Path,
) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    ledger = CreditLedger(path, clock=clock, sleep=clock.sleep)
    lost = await ledger.reserve(9)
    assert lost is not None
    await ledger.finish(lost, None, recovered=False)
    await ledger.finish(lost, 6, attributed=False)
    # A duplicated finish must not reclassify the team estimate as a direct charge.
    await ledger.finish(lost, 6, recovered=True)
    known = await ledger.reserve(9)
    assert known is not None
    await ledger.finish(known, 3)
    # A late outcome links to the provenance already recorded with the accepted charge.
    await ledger.finish(known, 6, recovered=True, attributed=False)
    restarted = CreditLedger(path, clock=clock)
    usage = await restarted.usage()
    assert (usage.used, usage.reserved, usage.uncertain) == (9, 0, 0)
    assert await restarted.reserve(9) is None
    assert (usage.recovered, usage.measured_calls, usage.measured_credits) == (1, 2, 3)
    assert usage.unresolved_measured == 1
