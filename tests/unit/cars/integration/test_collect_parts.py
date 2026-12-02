"""Each car-check part owns its result, including at the deadline."""

import asyncio

from hearth.cars.contracts import CarQuery, Report
from hearth.daemon.offer_car_plan import Part
from hearth.daemon.offer_cars import collect

_QUERY = CarQuery(kind="listings")
_REPORT = Report(rows=(), coverage=(), eligible=0, shown=0, excluded=(), sources=())


async def test_part_failure_keeps_healthy_sibling() -> None:
    failed = asyncio.Event()

    async def execute(part: Part) -> Report:
        if part.name == "History":
            failed.set()
            raise RuntimeError("upstream response body")
        await failed.wait()
        await asyncio.sleep(0)
        return _REPORT

    result = await collect((Part("Price", _QUERY), Part("History", _QUERY)), execute, budget_s=1)
    assert result["Price"].report is _REPORT
    assert "History" in result["History"].error
    assert "upstream response body" not in result["History"].error


async def test_keep_report_already_available_as_deadline_fires() -> None:
    async def execute(part: Part) -> Report:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            # An underlying reader can return its partial report when it gets the stop signal.
            return _REPORT

    result = await collect((Part("Price", _QUERY),), execute, budget_s=0)
    assert result["Price"].report is _REPORT


async def test_deadline_reply_precedes_slow_teardown() -> None:
    cleaning = asyncio.Event()
    release = asyncio.Event()
    stopped = asyncio.Event()

    async def execute(part: Part) -> Report:
        try:
            await asyncio.Future()
        finally:
            cleaning.set()
            await release.wait()
            stopped.set()

    call = asyncio.create_task(collect((Part("History", _QUERY),), execute, budget_s=0))
    try:
        await asyncio.wait_for(cleaning.wait(), timeout=2)
        done, _ = await asyncio.wait((call,), timeout=0.25)
        assert call in done, "car check still waiting for the blocked cleanup"
        assert call.result()["History"].error == "History did not finish before the call deadline."
    finally:
        release.set()
        await call
        await asyncio.wait_for(stopped.wait(), timeout=2)
