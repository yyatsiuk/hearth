"""Dispatch-time accounting and durable pacing for already-reserved calls."""

import asyncio
import multiprocessing
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.fallback.credits import CreditLedger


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


async def test_dispatch_rebinds_month_and_settlement_uses_canonical_reservation(
    tmp_path: Path,
) -> None:
    clock = Clock()
    clock.now = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC).timestamp()
    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep)
    reservation = await ledger.reserve(1)
    assert reservation is not None
    clock.now += 2
    async with ledger.dispatch(reservation) as dispatch:
        current = await dispatch.authorize(1)
        assert current is not None and current.month == "2026-12"
        await dispatch.started()
    # Cancellation may leave a caller holding the original immutable handle.
    await ledger.finish(reservation, 1)
    await ledger.finish(current, 1)
    usage = await ledger.usage()
    assert (usage.month, usage.used, usage.reserved) == ("2026-12", 1, 0)
    assert await ledger.reserve(1) is None


@pytest.mark.parametrize("reported", [None, 3])
async def test_dispatch_counts_an_earlier_reported_or_estimated_charge(
    tmp_path: Path, reported: int | None
) -> None:
    clock = Clock()
    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep)
    first, second = await ledger.reserve(2), await ledger.reserve(2)
    assert first is not None and second is not None
    await ledger.finish(first, reported)
    async with ledger.dispatch(second) as dispatch:
        assert (await dispatch.authorize(2) is None) is (reported is not None)
        assert await dispatch.authorize(1) is None
    await ledger.finish(second, 0)
    usage = await ledger.usage()
    assert (usage.used, usage.uncertain) == ((0, 1) if reported is None else (3, 0))


async def test_dispatch_uses_current_cap_and_rejects_full_destination_month(tmp_path: Path) -> None:
    clock = Clock()
    clock.now = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC).timestamp()
    ledger = CreditLedger(tmp_path / "cache.db", clock=clock, sleep=clock.sleep)
    old = await ledger.reserve(1)
    assert old is not None
    clock.now += 2
    current = await ledger.reserve(1)
    assert current is not None
    async with ledger.dispatch(old) as dispatch:
        assert await dispatch.authorize(1) is None
    async with ledger.dispatch(current) as dispatch:
        assert await dispatch.authorize(0) is None
    await ledger.finish(old, 0)
    await ledger.finish(current, 0)


async def test_dispatch_handoff_waits_for_actual_ack_across_instances(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    first = CreditLedger(path, clock=clock, sleep=clock.sleep)
    second = CreditLedger(path, clock=clock, sleep=clock.sleep)
    one, two = await first.reserve(2), await second.reserve(2)
    assert one is not None and two is not None
    attempted, entered = asyncio.Event(), asyncio.Event()
    starts: list[float] = []

    async def following() -> None:
        attempted.set()
        async with second.dispatch(two) as dispatch:
            entered.set()
            assert await dispatch.authorize(2) is not None
            starts.append(clock())
            await dispatch.started()

    async with first.dispatch(one) as dispatch:
        assert await dispatch.authorize(2) is not None
        pending = asyncio.create_task(following())
        await attempted.wait()
        assert not entered.is_set()
        clock.now += 30  # Connection setup can lag far behind the original reservation.
        starts.append(clock())
        await dispatch.started()
        await pending
    assert starts[1] - starts[0] >= 7.5
    await first.finish(one, 1)
    await second.finish(two, 1)


def _abandon_dispatch(path: str, now: float) -> None:
    async def run() -> None:
        ledger = CreditLedger(Path(path), clock=lambda: now)
        reservation = await ledger.reserve(2)
        assert reservation is not None
        async with ledger.dispatch(reservation) as dispatch:
            assert await dispatch.authorize(2) is not None
            os._exit(0)  # Simulate loss of the process between HTTP send and its acknowledgment.

    asyncio.run(run())


async def test_exited_dispatch_owner_retains_uncertainty_and_start_floor(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "cache.db"
    ledger = CreditLedger(path, clock=clock, sleep=clock.sleep)
    own = await ledger.reserve(2)
    assert own is not None
    clock.now += 8
    context = multiprocessing.get_context("spawn")
    process = context.Process(target=_abandon_dispatch, args=(str(path), clock()))
    process.start()
    await asyncio.to_thread(process.join, 3)
    assert process.exitcode == 0
    async with ledger.dispatch(own) as dispatch:
        assert clock.waits == [7.5]
        assert await dispatch.authorize(2) is not None
        assert await dispatch.authorize(1) is None
    await ledger.finish(own, 0)
    usage = await ledger.usage()
    assert (usage.used, usage.reserved, usage.uncertain) == (0, 1, 1)
