"""Each car-check part owns its result, including at the deadline."""

import asyncio
from collections.abc import Iterable

import pytest
from tests.support.fake_engine import FakeEngine

from hearth.daemon.offer_car_plan import Part
from hearth.daemon.offer_cars import collect, read_part
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.contracts import CarQuery, Report
from hearth.offers.cars.official.vpic import VPIC
from hearth.offers.cars.reader import PublicReader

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

    result = await collect(
        (Part("Price", _QUERY), Part("History", _QUERY)), execute, budget_s=1, unwinding=set()
    )
    assert result["Price"].report is _REPORT
    assert "History" in result["History"].error
    assert "upstream response body" not in result["History"].error


async def test_keep_completed_part_in_stale_pending_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finish = asyncio.Event()
    wait = asyncio.wait

    async def execute(part: Part) -> Report:
        await finish.wait()
        return _REPORT

    async def stale_wait[T](
        tasks: Iterable[asyncio.Task[T]],
        *,
        timeout: float,  # noqa: ASYNC109 - asyncio.wait's API
    ) -> tuple[set[asyncio.Task[T]], set[asyncio.Task[T]]]:
        done, pending = await wait(tasks, timeout=timeout)
        assert not done and len(pending) == 1
        # Return the snapshot taken at expiry after the pending part has finished normally.
        finish.set()
        await asyncio.gather(*pending)
        return done, pending

    monkeypatch.setattr(asyncio, "wait", stale_wait)
    result = await collect((Part("Price", _QUERY),), execute, budget_s=0, unwinding=set())
    assert result["Price"].report is _REPORT


async def test_decode_deadline_returns_while_public_reader_cancels() -> None:
    cleaning = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()
    query = CarQuery(kind="facts", topic="decode", vin="000TEST023X000341")

    class SlowEngine(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            assert VPIC.matches(url)
            try:
                return await asyncio.Future[Document]()
            finally:
                cleaning.set()
                await release.wait()

    reader = PublicReader(SlowEngine(), query, families=(VPIC,))

    async def execute(part: Part) -> Report:
        try:
            return await read_part(part, lambda _: reader, (VPIC,))
        except asyncio.CancelledError:
            cancelled.set()
            raise

    call = asyncio.create_task(
        collect((Part("Decode", query),), execute, budget_s=0.1, unwinding=set())
    )
    try:
        await asyncio.wait_for(cleaning.wait(), timeout=10)
        done, _ = await asyncio.wait((call,), timeout=0.25)
        assert call in done, "car check still waiting for the blocked cleanup"
        outcome = call.result()["Decode"]
        assert outcome.report is None
        assert outcome.error == "Decode did not finish before the call deadline."
    finally:
        release.set()
        await call
        await asyncio.wait_for(cancelled.wait(), timeout=10)


async def test_disconnect_at_deadline_leaves_reader_unwinding() -> None:
    release = asyncio.Event()
    closed = asyncio.Event()
    unwinding: set[asyncio.Task[object]] = set()

    async def read(part: Part) -> Report:
        try:
            return await asyncio.Future[Report]()
        finally:
            call.cancel()  # Disconnect after the deadline has already stopped this reader.
            await release.wait()
            closed.set()

    call = asyncio.create_task(
        collect((Part("Price", _QUERY),), read, budget_s=0, unwinding=unwinding)
    )
    try:
        with pytest.raises(asyncio.CancelledError):
            await call
        assert unwinding, "disconnect interrupted the reader's cleanup"
    finally:
        release.set()
        await asyncio.gather(*unwinding, return_exceptions=True)
    assert closed.is_set()
