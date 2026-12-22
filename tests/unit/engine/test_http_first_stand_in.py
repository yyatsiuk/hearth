"""An evidence call's page: its glance render, or its plain reading standing in for it."""

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from hearth.answers.evidence.sources import _method
from hearth.config import Settings
from hearth.egress.transport import RoutedTransport
from hearth.engine import Engine
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.reading.request_budget import current_budget
from hearth.request_context import current_job, glancing, standing_in, urgent
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import (
    ARTICLE,
    HOST,
    Site,
    browser_document,
    trust,
)

SETTINGS = Settings(http_first={"enabled": True})
# Chrome beside the plain request from the start: for the race once both reads run. The wait
# before Chrome is tested in test_http_first_chrome_later.py.
BESIDE = Settings(http_first={"enabled": True}, evidence={"render_after_s": 0})


class Slot:
    """The call's side of one page (read_set.py), driven by the test."""

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.offers: list[str] = []
        self.declines = 0  # told that no passing plain reading will come
        self.call_needs_it = asyncio.Event()
        self.tracked: list[asyncio.Future[Any]] = []

    def offer(self, final_url: str) -> None:
        self.offers.append(final_url)

    def declined(self) -> None:
        self.declines += 1

    async def needed(self) -> None:
        await self.call_needs_it.wait()

    def track(self, work: asyncio.Future[Any]) -> None:
        self.tracked.append(work)


class Cache:
    def __init__(self) -> None:
        self.written: list[Document] = []

    async def get(self, url: str, options: ScrapeOptions) -> Document | None:
        return None

    async def put(self, url: str, options: ScrapeOptions, document: Document) -> None:
        self.written.append(document)


@contextmanager
def evidence_page(slot: Slot) -> Iterator[None]:
    tokens = (current_job.set("batch"), glancing.set(True), standing_in.set(slot))
    try:
        yield
    finally:
        standing_in.reset(tokens[2])
        glancing.reset(tokens[1])
        current_job.reset(tokens[0])


async def read(engine: Engine, slot: Slot, path: str) -> tuple[Document, float]:
    options = ScrapeOptions(timeout_s=slot.deadline - asyncio.get_running_loop().time())
    started = time.monotonic()
    with evidence_page(slot):
        document = await engine.scrape(HOST + path, options.model_copy(update={"fallback": False}))
    return document, time.monotonic() - started


def needed_after(slot: Slot, seconds: float) -> None:
    asyncio.get_running_loop().call_later(seconds, slot.call_needs_it.set)


async def test_a_render_not_back_when_the_call_needs_the_page_is_answered_by_its_plain_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.hold = asyncio.Event()  # Chrome never finishes the page
    cache = Cache()
    async with Engine(BESIDE, gate=SchemeGate(), cache=cache, passes=None) as engine:
        slot = Slot(asyncio.get_running_loop().time() + 5)
        needed_after(slot, 0.3)
        document, took = await read(engine, slot, "/slow")
        record = await engine.http_first.store.get(HOST)
        assert not engine.http_first._tasks
    assert 0.3 <= took < 0.5
    # Asked at once, beside the render, and offered to the call as soon as it passed.
    assert site.requests == [HOST + "/slow"] and slot.offers == [HOST + "/slow"]
    assert document.ok and document.tier == "direct"
    assert document.meta["html_source"] == "http_stand_in" and _method(document) == "plain HTTP"
    assert "promotes the standby" in document.markdown and slot.declines == 0
    # The render was given up and its page closed; the call can see that work end.
    assert "render cancelled" in site.events and "page closed" in site.events
    assert len(slot.tracked) == 1 and slot.tracked[0].done()
    # A reading that can hold less than the page is never cached, and says nothing of the host.
    assert cache.written == [] and record.streak == 0


async def test_a_render_back_first_is_the_reading_and_its_plain_request_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.delay, site.gate = 0.2, asyncio.Event()  # the plain response never comes
    cache = Cache()
    async with Engine(BESIDE, gate=SchemeGate(), cache=cache, passes=None) as engine:
        slot = Slot(asyncio.get_running_loop().time() + 5)
        needed_after(slot, 0.05)  # needed early, but there is no plain reading to take
        document, took = await read(engine, slot, "/page")
        record = await engine.http_first.store.get(HOST)
        # Nothing of the read runs on after it returned: no comparison follows it.
        assert not engine.http_first._tasks
    assert document.tier == "browser" and 0.2 <= took < 1.0  # the plain one would take 5 s
    assert site.events == ["render", "plain", "rendered", "plain cancelled"]
    assert cache.written == [] and record.streak == 0 and not slot.offers


@pytest.mark.parametrize("status", [403, 200])
async def test_without_a_passing_plain_reading_the_render_keeps_its_time(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    # A refusal, or a shell too thin to pass the checks.
    html = ARTICLE if status == 403 else "<html><body><main>Loading</main></body></html>"
    site = Site(monkeypatch, lambda _: httpx.Response(status, html=html))
    site.delay = 0.4
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        slot = Slot(asyncio.get_running_loop().time() + 5)
        needed_after(slot, 0.1)
        document, took = await read(engine, slot, "/walled")
    assert document.tier == "browser" and took >= 0.4
    assert site.requests == [HOST + "/walled"] and not slot.offers
    # The call learns at once that only the render can answer: it may read a spare beside it.
    assert slot.declines == 1


async def test_a_page_not_asked_over_plain_http_is_declined_before_its_render(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.delay = 0.2
    declined_while_rendering: list[bool] = []
    async with Engine(Settings(http_first={"enabled": False}), gate=SchemeGate()) as engine:
        slot = Slot(asyncio.get_running_loop().time() + 5)
        slot.declined = lambda: declined_while_rendering.append(not site.renders)  # type: ignore[method-assign]
        document, _ = await read(engine, slot, "/rendered-only")
    assert document.tier == "browser" and site.requests == []
    assert declined_while_rendering == [True]


@pytest.mark.slow
async def test_the_deadline_ends_a_page_with_neither_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(403, html=ARTICLE))
    site.hold = asyncio.Event()
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        slot = Slot(asyncio.get_running_loop().time() + 0.8)
        document, took = await read(engine, slot, "/stuck")
    assert document.status == "error" and document.block and document.block.kind == "timeout"
    # The limit is the call's wall clock; the render's page is closed before the reply.
    assert 0.8 <= took < 1.0
    assert site.events[-2:] == ["render cancelled", "page closed"]


async def test_a_trusted_hosts_page_is_served_as_today_and_starts_no_background_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    cache = Cache()
    settings = Settings(http_first={"enabled": True, "spot_check_every": 1})
    async with Engine(settings, gate=SchemeGate(), cache=cache, passes=None) as engine:
        await trust(engine)
        slot = Slot(asyncio.get_running_loop().time() + 5)
        document, _ = await read(engine, slot, "/doc")
        # A spot check is due on every read here, but an evidence call starts none.
        assert not engine.http_first._tasks
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "direct" and document.meta["html_source"] == "http_first"
    assert site.renders == [] and record.trusted and record.since_check == 1
    # The same reading a scrape would serve: cached as usual.
    assert [d.meta["html_source"] for d in cache.written] == ["http_first"]


async def test_a_deep_search_glance_still_stays_in_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        token = glancing.set(True)
        try:
            document = await engine.scrape(HOST + "/deep", ScrapeOptions(fresh=True))
        finally:
            glancing.reset(token)
    assert document.tier == "browser" and site.requests == []


@pytest.mark.slow
async def test_time_queued_for_chrome_or_the_host_counts_against_the_calls_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A batch read leaves queued time out of its limit; an evidence call's read does not.
    async def queued_then_rendered(
        reader: BrowserReader, url: str, options: ScrapeOptions, deadline: float, **_: object
    ) -> ScrapeResult:
        budget = current_budget.get()
        assert budget is not None
        with budget.queued():  # waiting for a Chrome tab or the host's slot
            await asyncio.sleep(0.5)
        await asyncio.sleep(0.3)
        return ScrapeResult(browser_document(url))

    Site(monkeypatch, lambda _: httpx.Response(403, html=ARTICLE))
    monkeypatch.setattr(BrowserReader, "read", queued_then_rendered)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        slot = Slot(asyncio.get_running_loop().time() + 0.6)
        document, took = await read(engine, slot, "/queued")
    assert document.status == "error" and document.block and document.block.kind == "timeout"
    assert 0.6 <= took < 0.75


async def test_the_plain_request_goes_ahead_of_renders_queued_for_its_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.hold = asyncio.Event()
    receive = RoutedTransport.handle_async_request  # the site's own, patched above
    asked_urgently: list[bool] = []

    async def recording(transport: RoutedTransport, request: httpx.Request) -> httpx.Response:
        asked_urgently.append(urgent.get())  # what the host's gate sees (policy.py)
        return await receive(transport, request)

    monkeypatch.setattr(RoutedTransport, "handle_async_request", recording)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        slot = Slot(asyncio.get_running_loop().time() + 5)
        needed_after(slot, 0.1)
        document, _ = await read(engine, slot, "/evidence")
        # An ordinary read's rescue asks in its turn.
        site.hold.set()
        await engine.scrape(HOST + "/ordinary", ScrapeOptions(fresh=True, timeout_s=1))
        await engine.http_first.drain()
    assert document.meta["html_source"] == "http_stand_in"
    assert asked_urgently == [True, False]
