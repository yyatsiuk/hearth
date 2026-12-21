"""A host's reads leave a Chrome tab for other hosts, however each read was asked for."""

import asyncio
import time
from collections import Counter, defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Page

from hearth.config import BrowserSettings
from hearth.engine import Engine
from hearth.engine.browser import reader as reader_module
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.page_read import OpenPage
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions
from hearth.request_context import glance
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.fake_engine import page

HOST = "paced.example.test"
URL = f"https://{HOST}/article"
OTHER = "https://other.example.test/article"
SEARCH, SINGLE = True, False


class Browser:
    """Chrome's tab slots and pages: a page of a host in `hold` stays open until `release`."""

    def __init__(self, max_tabs: int, *, hold: frozenset[str] = frozenset(), work_s: float = 0):
        self.max_tabs, self.hold, self.work_s = max_tabs, hold, work_s
        self.slots = asyncio.Semaphore(max_tabs)
        self.release = asyncio.Event()
        self.opened: list[str] = []
        self.peak: Counter[str] = Counter()
        self._active: Counter[str] = Counter()
        self._started: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)

    def started(self, url: str) -> asyncio.Event:
        return self._started[url]

    @asynccontextmanager
    async def tab(self) -> AsyncIterator[tuple[Page, None]]:
        async with self.slots:
            yield Mock(spec=Page), None

    async def read_page(self, tab: OpenPage, **kw: object) -> ScrapeResult:
        host = urlsplit(tab.url).hostname or ""
        self.opened.append(tab.url)
        self._active[host] += 1
        self.peak[host] = max(self.peak[host], self._active[host])
        self.started(tab.url).set()
        try:
            if host in self.hold:
                await self.release.wait()  # This tab still waits for its host's admission.
            else:
                await asyncio.sleep(self.work_s)
        finally:
            self._active[host] -= 1
        return ScrapeResult(page(tab.url))


@asynccontextmanager
async def serving(
    monkeypatch: pytest.MonkeyPatch, browser: Browser
) -> AsyncIterator[BrowserReader]:
    monkeypatch.setattr(reader_module, "BrowserFetch", lambda *a, **kw: nullcontext(Mock()))
    monkeypatch.setattr(reader_module, "read_page", browser.read_page)
    chrome = ChromeManager(BrowserSettings(max_tabs=browser.max_tabs))
    async with Engine(browser=chrome, cache=NullCache(), gate=SchemeGate()) as engine:
        monkeypatch.setattr(engine.browser_reader, "page", browser.tab)
        yield engine.browser_reader


def start(reader: BrowserReader, url: str, *, search: bool = False) -> asyncio.Task[ScrapeResult]:
    """One caller's read: a search's glance, or a plain scrape."""
    with glance() if search else nullcontext():
        return asyncio.create_task(reader.read(url, ScrapeOptions(), time.monotonic() + 10))


async def settled(*tasks: asyncio.Task[ScrapeResult]) -> None:
    await asyncio.wait_for(asyncio.gather(*tasks), 5)


@pytest.mark.parametrize(
    "asks",
    [(SINGLE, SINGLE, SINGLE), (SEARCH, SINGLE, SEARCH), (SINGLE, SEARCH, SINGLE)],
    ids=["scrapes", "search-around-a-scrape", "scrape-around-a-search"],
)
async def test_a_crowded_host_leaves_a_tab_for_another_host(
    monkeypatch: pytest.MonkeyPatch, asks: tuple[bool, bool, bool]
) -> None:
    browser = Browser(3, hold=frozenset({HOST}))
    urls = [URL, URL + "/second", URL + "/third"]
    async with serving(monkeypatch, browser) as reader:
        tasks = []
        try:
            for url, search in zip(urls[:2], asks[:2], strict=True):
                tasks.append(start(reader, url, search=search))
                async with asyncio.timeout(1):
                    await browser.started(url).wait()
            tasks.append(start(reader, urls[2], search=asks[2]))
            peer = start(reader, OTHER)
            tasks.append(peer)
            async with asyncio.timeout(1):
                await peer
            # The third read of the host waits outside Chrome for one of its first two.
            assert browser.opened == [*urls[:2], OTHER]
        finally:
            browser.release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
    assert browser.opened == [*urls[:2], OTHER, urls[2]]
    assert browser.peak[HOST] == 2


async def test_cancelled_reads_return_their_room_to_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = Browser(3, hold=frozenset({HOST}))
    async with serving(monkeypatch, browser) as reader:
        holder, second = start(reader, URL), start(reader, URL + "/second")
        await asyncio.wait_for(browser.started(URL + "/second").wait(), 1)
        queued = start(reader, URL + "/third")
        await asyncio.sleep(0)
        assert not browser.started(URL + "/third").is_set()
        queued.cancel()
        holder.cancel()
        await asyncio.gather(queued, holder, return_exceptions=True)
        fourth = start(reader, URL + "/fourth")
        try:
            await asyncio.wait_for(browser.started(URL + "/fourth").wait(), 1)
            assert browser.opened == [URL, URL + "/second", URL + "/fourth"]
        finally:
            browser.release.set()
            await asyncio.gather(second, fourth, return_exceptions=True)


async def test_one_tab_serves_a_crowded_host_then_another_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = Browser(1, hold=frozenset({HOST}))
    async with serving(monkeypatch, browser) as reader:
        first = start(reader, URL)
        await asyncio.wait_for(browser.started(URL).wait(), 1)
        rest = [start(reader, URL + "/second"), start(reader, URL + "/glance", search=SEARCH)]
        peer = start(reader, OTHER)
        await asyncio.sleep(0.02)
        assert browser.opened == [URL]
        browser.release.set()
        await settled(first, *rest, peer)
    assert sorted(browser.opened) == sorted([URL, URL + "/second", URL + "/glance", OTHER])
    assert max(browser.peak.values()) == 1


@pytest.mark.parametrize(("max_tabs", "per_host"), [(1, 1), (2, 1), (4, 3), (8, 7)])
async def test_work_for_one_host_runs_in_every_tab_but_one(
    monkeypatch: pytest.MonkeyPatch, max_tabs: int, per_host: int
) -> None:
    browser = Browser(max_tabs, work_s=0.02)
    async with serving(monkeypatch, browser) as reader:
        await settled(*(start(reader, f"{URL}/{i}") for i in range(12)))
    assert len(browser.opened) == 12
    assert browser.peak[HOST] == per_host
