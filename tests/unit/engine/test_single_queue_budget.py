"""Single reads keep their reading time while queued, within the caller's wall limit."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.engine.table import read as table_read
from hearth.engine.table.text import downloaded_rows
from hearth.models import ScrapeOptions
from hearth.ports import Admission
from hearth.reading import timing
from hearth.reading.focus import Focus
from hearth.reading.request_budget import RequestBudget, current_budget
from hearth.request_context import Job, request_scope
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.fake_engine import page
from tests.unit.engine.test_http_first_router import Site

URL = "https://example.test/page"


class Clock:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        loop = asyncio.get_running_loop()
        self.now = loop.time()
        monkeypatch.setattr(loop, "time", lambda: self.now)
        monkeypatch.setattr(timing, "time", SimpleNamespace(monotonic=lambda: self.now))


@pytest.mark.parametrize("job", ["scrape", "batch", "crawl"])
async def test_wait_preserves_reading_time_and_extension_ceiling(
    monkeypatch: pytest.MonkeyPatch, job: Job
) -> None:
    clock = Clock(monkeypatch)
    start = clock.now
    deadlines: list[float] = []

    async def read(*args: object, **kwargs: object) -> ScrapeResult:
        budget = current_budget.get()
        assert budget
        with budget.reader_queue():
            clock.now += 50
        deadlines.append(budget.deadline - start)
        budget.extend_to(200)
        deadlines.append(budget.deadline - start)
        return ScrapeResult(page(URL))

    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        install_browser_read(monkeypatch, engine, read)
        with request_scope(job):
            doc = await engine.scrape(URL, ScrapeOptions(browser_http=False, fallback=False))
    assert doc.ok
    # The clock starts at the machine's uptime, so a difference carries its rounding.
    assert deadlines == pytest.approx([80, 120 if job == "scrape" else 170])


@pytest.mark.parametrize("limit", [None, 7.0])
async def test_tab_wait_ends_at_wall_and_tab_never_opens(
    monkeypatch: pytest.MonkeyPatch, limit: float | None
) -> None:
    clock = Clock(monkeypatch)
    waiting = asyncio.Event()
    opened: list[bool] = []

    async def observe(*args: object, **kwargs: object) -> frozenset[str]:
        opened.append(True)
        pytest.fail("Chrome must not open after the deadline")

    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        monkeypatch.setattr(engine.browser, "_context_ids", observe)
        lock = engine.browser._lock
        async with lock:
            acquire = lock.acquire

            async def joined() -> bool:
                waiting.set()
                return await acquire()

            monkeypatch.setattr(lock, "acquire", joined)
            read = asyncio.create_task(
                engine.scrape(
                    URL, ScrapeOptions(timeout_s=limit, browser_http=False, fallback=False)
                )
            )
            await waiting.wait()
            clock.now += limit or 120
            # Release in the same loop turn as the timer becomes due.
        doc = await read
        assert not lock.locked()
        assert engine.browser._slots._value == engine.browser.settings.max_tabs
    assert not opened
    assert doc.block and doc.block.kind == "timeout"
    assert f"{limit or 120:.1f} s" in doc.block.evidence
    assert "page was never requested" in doc.block.evidence
    assert "batch" in doc.block.suggestion and "Retry" in doc.block.suggestion


async def test_cancel_queued_singles_returns_all_eight_tabs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        entered = 0
        all_waiting = asyncio.Event()
        slots = engine.browser._slots
        acquire = slots.acquire

        async def joined() -> bool:
            nonlocal entered
            entered += 1
            if entered == 32:
                all_waiting.set()
            return await acquire()

        monkeypatch.setattr(slots, "acquire", joined)
        async with engine.browser._lock:
            reads = [
                # Distinct hosts reach the global pool. One host now queues before it.
                asyncio.create_task(
                    engine.scrape(
                        f"https://h{i}.example.test/page", ScrapeOptions(browser_http=False)
                    )
                )
                for i in range(32)
            ]
            await asyncio.wait_for(all_waiting.wait(), 5)
            assert slots.locked()
            for read in reads:
                read.cancel()
            await asyncio.gather(*reads, return_exceptions=True)
            assert all(read.cancelled() for read in reads)
            assert slots._value == 8 and not slots._waiters
            assert not engine.browser._lock._waiters


@pytest.mark.parametrize("limit", [None, 7.0])
async def test_suspended_wait_times_out_even_when_no_permit_is_released(
    monkeypatch: pytest.MonkeyPatch, limit: float | None
) -> None:
    clock = Clock(monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()

    async def read(*args: object, **kwargs: object) -> ScrapeResult:
        budget = current_budget.get()
        assert budget
        with budget.reader_queue():
            entered.set()
            await release.wait()
        return ScrapeResult(page(URL))

    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        install_browser_read(monkeypatch, engine, read)
        task = asyncio.create_task(
            engine.scrape(URL, ScrapeOptions(browser_http=False, timeout_s=limit))
        )
        try:
            await entered.wait()
            if limit is None:
                clock.now += 31
                for _ in range(8):
                    await asyncio.sleep(0)
                assert not task.done()
                clock.now += 89
            else:
                clock.now += limit
            for _ in range(8):
                await asyncio.sleep(0)
            assert task.done()
            doc = task.result()
            assert doc.block and doc.block.kind == "timeout"
            assert "page was never requested" in doc.block.evidence
        finally:
            release.set()
            await task


async def test_host_turn_granted_at_deadline_never_sends_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock(monkeypatch)
    sent: list[str] = []

    class LateGate(SchemeGate):
        @asynccontextmanager
        async def slot(self, url: str) -> AsyncIterator[Admission]:
            clock.now += 7
            yield await self.allows(url)

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, text="too late")

    gate = LateGate()
    async with Engine(
        cache=NullCache(),
        gate=gate,
        direct=DirectClient(gate, transport=httpx.MockTransport(respond)),
    ) as engine:
        doc = await engine.scrape(URL + ".txt", ScrapeOptions(timeout_s=7))
    assert not sent
    assert doc.block and doc.block.kind == "timeout"
    assert "7.0 s for a turn on this host" in doc.block.evidence


async def test_plain_rescue_contact_prevents_a_false_unrequested_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock(monkeypatch)
    contacted = asyncio.Event()
    entered = asyncio.Event()
    site = Site(monkeypatch, lambda _: httpx.Response(403, text="refused"))

    async def wait(*args: object, **kwargs: object) -> ScrapeResult:
        budget = current_budget.get()
        assert budget
        with budget.reader_queue():
            entered.set()
            await contacted.wait()
            raise TimeoutError("Read timed out")

    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        install_browser_read(monkeypatch, engine, wait)
        read = asyncio.create_task(engine.scrape(URL, ScrapeOptions(fallback=False)))
        try:
            await entered.wait()
            clock.now += engine.http_first.rescue_after_s + 1
            await site.asked.wait()
        finally:
            contacted.set()
        doc = await read
    assert doc.block and doc.block.kind == "timeout" and site.requests
    assert "never requested" not in doc.block.evidence


@pytest.mark.parametrize("focus_limit", [None, 45])
async def test_extensionless_table_scan_keeps_its_remaining_time(
    monkeypatch: pytest.MonkeyPatch, focus_limit: int | None
) -> None:
    clock = Clock(monkeypatch)
    start = clock.now
    slots = asyncio.Semaphore(0)
    doc = page(URL, text="year,value\n2024,7")
    focus = Focus("2024", 500, deadline=start + focus_limit if focus_limit else None)
    deadlines: list[float] = []

    async def scan(path, focus, encoding, deadline, **kwargs):  # type: ignore[no-untyped-def]
        deadlines.append(deadline - start)
        return "2024,7"

    monkeypatch.setattr(table_read, "_worker", scan)
    async with RequestBudget.for_page(ScrapeOptions()) as budget:
        task = asyncio.create_task(downloaded_rows(doc, focus, budget.deadline, slots))
        await asyncio.sleep(0)
        clock.now += 35
        slots.release()
        assert (await task).ok
    assert deadlines == [pytest.approx(focus_limit or 65)]
