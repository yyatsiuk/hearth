"""Keep a held Chrome lock and a JSON request independent."""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest

from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.queue import BrowserQueue
from hearth.engine.direct import api_data
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.models import Document, ScrapeOptions
from hearth.ports import Admission
from hearth.reading.request_budget import RequestBudget
from hearth.request_context import host_place
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_single_queue_budget import Clock
from tests.unit.test_host_order import Place

URL = "https://api.example.test/v1/measurements"


async def test_browser_operation_can_start_while_another_read_sets_up_its_context() -> None:
    manager = ChromeManager()
    async with manager._lock, asyncio.timeout(0.1), manager.operation():
        pass
    await manager.close()


async def test_extensionless_api_json_uses_direct_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == URL
        return httpx.Response(200, json={"latest": 42}, headers={"x-ratelimit-remaining": "0"})

    async def browser(*args: object, **kwargs: object) -> None:
        pytest.fail("An admitted JSON response needs no Chrome context")

    async with Engine(gate=SchemeGate()) as engine:
        await engine._api_data.client.close()
        engine._api_data.client = DirectClient(
            engine.gate, transport=httpx.MockTransport(answer), public_html=True, data_only=True
        )
        install_browser_read(monkeypatch, engine, browser)
        result = await engine.scrape(URL, ScrapeOptions(fresh=True, fallback=False))
    assert result.ok and result.tier == "direct"
    assert result.content_type == "json" and result.markdown == '{"latest":42}'


async def test_one_tab_pool_can_still_serve_a_search() -> None:
    queue = BrowserQueue()
    async with asyncio.timeout(1), queue.tab_room("paced.test", 1):
        pass


async def test_tab_permit_granted_at_deadline_returns_to_waiting_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock(monkeypatch)
    queue = BrowserQueue()

    async def next_tab() -> None:
        async with queue.tab_room("paced.test", 3):
            pass

    async with queue.tab_room("paced.test", 3):
        async with RequestBudget(10, exclude_queue=False, wall_deadline=clock.now + 1):
            clock.now += 1
            with pytest.raises(TimeoutError):
                await next_tab()
        next_read = asyncio.create_task(next_tab())
        try:
            await asyncio.sleep(0)
            assert next_read.done()
            await next_read
        finally:
            next_read.cancel()
            await asyncio.gather(next_read, return_exceptions=True)


async def test_batch_navigation_wait_is_local_to_host() -> None:
    queue = BrowserQueue()
    queued = asyncio.Event()
    finished = asyncio.Event()

    async def next_on_host() -> None:
        queued.set()
        async with queue.turn("paced.test"):
            finished.set()

    async with queue.turn("paced.test") as handoff:
        next_page = asyncio.create_task(next_on_host())
        try:
            await queued.wait()
            async with asyncio.timeout(0.1), queue.turn("other.test"):
                assert not finished.is_set()
            handoff()
            async with asyncio.timeout(0.1):
                await finished.wait()
        finally:
            next_page.cancel()
            await asyncio.gather(next_page, return_exceptions=True)


async def test_finishing_an_early_handoff_preserves_the_next_browser_turn() -> None:
    queue = BrowserQueue()
    started, entered = asyncio.Event(), asyncio.Event()

    async def third_page() -> None:
        started.set()
        async with queue.turn("paced.test"):
            entered.set()

    async with AsyncExitStack() as first:
        handoff = await first.enter_async_context(queue.turn("paced.test"))
        handoff()
        async with queue.turn("paced.test"):
            await first.aclose()
            third = asyncio.create_task(third_page())
            await started.wait()
            assert not entered.is_set()
        await third
    assert entered.is_set()


async def test_cancelling_the_last_waiter_after_handoff_forgets_the_host() -> None:
    queue = BrowserQueue()
    started = asyncio.Event()

    async def next_page() -> None:
        started.set()
        async with queue.turn("paced.test"):
            pytest.fail("The waiter was cancelled before it took the turn")

    async with queue.turn("paced.test"):
        waiter = asyncio.create_task(next_page())
        await started.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert "paced.test" not in queue._hosts


async def test_a_better_ranked_page_of_the_call_sets_up_beside_the_lower_ranked_holder() -> None:
    queue, call, other = BrowserQueue(), object(), object()
    entered: list[str] = []

    async def render(name: str, place: Place) -> None:
        host_place.set(place)
        async with queue.turn("paced.test"):
            entered.append(name)
            await asyncio.sleep(0.05)

    host_place.set(Place(call, 2, only_render=True))
    async with queue.turn("paced.test"):
        # The holder waits for admission inside Chrome: result 1 of its call does not wait
        # for it, another call's page does.
        first = asyncio.create_task(render("1", Place(call, 0, only_render=True)))
        theirs = asyncio.create_task(render("theirs", Place(other, 0, only_render=True)))
        await asyncio.sleep(0.02)
        assert entered == ["1"]
    await asyncio.gather(first, theirs)
    assert entered == ["1", "theirs"]


async def test_api_probe_leaves_redirects_and_browser_override_to_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://elsewhere.test/redirect"})

    async def browser(url: str, *args: object, **kwargs: object) -> ScrapeResult:
        doc = Document(
            url=url, final_url=url, status="ok", markdown="Rendered", fetched_at=datetime.now(UTC)
        )
        return ScrapeResult(doc)

    async with Engine(gate=SchemeGate()) as engine:
        await engine._api_data.client.close()
        engine._api_data.client = DirectClient(
            engine.gate, transport=httpx.MockTransport(answer), public_html=True, data_only=True
        )
        install_browser_read(monkeypatch, engine, browser)
        redirected = await engine.scrape(URL, ScrapeOptions(fresh=True, fallback=False))
        forced = await engine.scrape(
            URL, ScrapeOptions(fresh=True, fallback=False, browser_http=False)
        )
    assert requests == [URL]
    assert redirected.markdown == forced.markdown == "Rendered"


async def test_timeout_reports_reader_and_site_times() -> None:
    sent = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        sent.set()
        await asyncio.sleep(2)
        return httpx.Response(200, text="too late")

    gate = SchemeGate()
    async with Engine(
        gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(slow))
    ) as engine:
        result = await engine.scrape(
            "https://fixture.test/slow.txt",
            ScrapeOptions(fresh=True, fallback=False, timeout_s=0.2),
        )
    assert sent.is_set()
    assert result.block and result.block.kind == "timeout"
    times = re.search(r"reader wait 0\.0 s, site ([0-9.]+) s", result.block.evidence)
    assert times and float(times[1]) > 0


async def test_paced_api_does_not_fall_back_while_waiting_for_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class PacedGate(SchemeGate):
        @asynccontextmanager
        async def slot(self, url: str) -> AsyncIterator[Admission]:
            await asyncio.sleep(0.15)
            yield await self.allows(url)

    monkeypatch.setattr(api_data, "PROBE_S", 0.1)

    async def browser(*args: object, **kwargs: object) -> None:
        pytest.fail("Waiting for host pacing does not require Chrome")

    async with Engine(gate=PacedGate()) as engine:
        await engine._api_data.client.close()
        engine._api_data.client = DirectClient(
            engine.gate,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"latest": 42})),
            public_html=True,
            data_only=True,
        )
        install_browser_read(monkeypatch, engine, browser)
        result = await engine.scrape(URL, ScrapeOptions(fresh=True, fallback=False, timeout_s=1))
    assert result.ok and result.tier == "direct"
