"""Browser reads share capacity and retain Chrome across gaps between pages."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager, nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import BrowserContext, Page

from hearth.config import BrowserSettings, Settings
from hearth.engine import Engine
from hearth.engine.browser import reader as reader_module
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.page_read import OpenPage
from hearth.engine.challenge import controller
from hearth.engine.result import ScrapeResult
from hearth.models import ScrapeOptions
from hearth.raw_resource import RawResource
from hearth.request_context import glance, host_place, original_public, request_scope
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.fake_engine import page
from tests.unit.engine.test_browser_operation_cleanup import _kept_browser
from tests.unit.test_host_order import Place
from tests.unit.test_one_budget import wall

URL = "https://example.test/article"


async def test_tab_capacity_is_shared_by_reads_and_background_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(browser=BrowserSettings(max_tabs=1))
    options = ScrapeOptions(browser_recovery=True)
    deadline = time.monotonic() + 30
    recovering, release = asyncio.Event(), asyncio.Event()
    opened: list[str] = []
    active = peak = 0

    def open_tab() -> Page:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        return Mock(spec=Page)

    def close_tab() -> None:
        nonlocal active
        active -= 1

    async def recovery(url: str, **kwargs: object) -> controller.RecoveryRead:
        open_tab()
        opened.append(url)
        recovering.set()
        try:
            await release.wait()
            return controller.RecoveryRead(page(url))
        finally:
            close_tab()

    async def read(tab: OpenPage, **kw: object) -> ScrapeResult:
        opened.append(tab.url)
        return ScrapeResult(page(tab.url))

    # Replace the transports only. The real page manager and HTTP-first callback own admission.
    proxy = dict.fromkeys(("server", "username", "password", "bypass"), "fixture")
    monkeypatch.setattr(
        reader_module, "ProxyBridge", lambda *a, **kw: nullcontext(Mock(proxy=proxy))
    )
    monkeypatch.setattr(reader_module, "BrowserFetch", lambda *a, **kw: nullcontext(Mock()))
    monkeypatch.setattr(reader_module, "read_page", read)
    monkeypatch.setattr(controller, "read_with_artifact", recovery)
    async with Engine(settings, cache=NullCache(), gate=SchemeGate()) as engine:
        context = AsyncMock(spec=BrowserContext)
        context.new_page.side_effect = open_tab
        context.close.side_effect = close_tab
        monkeypatch.setattr(engine.browser, "_context", AsyncMock(return_value=context))
        async with asyncio.TaskGroup() as group:
            group.create_task(engine._recovery.recover(wall(URL), options, deadline))
            await asyncio.wait_for(recovering.wait(), 10)
            group.create_task(engine.browser_reader.read(URL + "/read", options, deadline))
            group.create_task(engine.browser_reader.compare(URL + "/compare", options))
            url = URL + "/background"
            assert engine.http_first._spawn(
                url, engine.http_first._spot_check(url, options, page(url))
            )
            # Each runnable read reaches its first suspension before the slot is released.
            await asyncio.sleep(0)
            release.set()
            await engine.http_first.drain()
    assert sorted(opened) == sorted([URL, URL + "/read", URL + "/compare", url])
    assert peak == settings.browser.max_tabs


async def test_compare_keeps_chrome_alive_between_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(browser=BrowserSettings(idle_close_s=0))
    waiting, finish = asyncio.Event(), asyncio.Event()

    async def read(*args: object, **kwargs: object) -> ScrapeResult:
        waiting.set()
        await finish.wait()
        return ScrapeResult(page(URL))

    async with Engine(settings, cache=NullCache(), gate=SchemeGate()) as engine:
        closed = _kept_browser(engine.browser)
        monkeypatch.setattr(engine.browser_reader, "read", read)
        async with asyncio.TaskGroup() as group:
            async with engine.operation():
                comparison = group.create_task(engine.browser_reader.compare(URL, ScrapeOptions()))
                await waiting.wait()
            assert not closed.is_set()
            finish.set()
        assert comparison.result().ok and closed.is_set()


async def test_reader_shares_the_engines_constructor_dependencies() -> None:
    async with Engine(cache=NullCache(), gate=SchemeGate(), unlock_available=False) as engine:
        reader = engine.browser_reader
        assert reader._chrome is engine.browser
        assert reader._unlock_available is engine.unlock_available
        assert reader._passes is engine.passes
        assert reader._gate is engine.gate
        assert reader._settings is engine.settings


async def test_crowded_search_host_leaves_a_tab_for_another_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chrome = ChromeManager(BrowserSettings(max_tabs=3))
    slots = asyncio.Semaphore(chrome.settings.max_tabs)
    first, second, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    opened: list[str] = []
    other = "https://other.example.test/article"

    @asynccontextmanager
    async def tab() -> AsyncIterator[tuple[Page, None]]:
        async with slots:
            yield Mock(spec=Page), None

    async def read(tab: OpenPage, **kw: object) -> ScrapeResult:
        opened.append(tab.url)
        if tab.url != other:
            (second if tab.url.endswith("/second") else first).set()
            await release.wait()  # This tab still waits for its first host admission.
        return ScrapeResult(page(tab.url))

    monkeypatch.setattr(reader_module, "BrowserFetch", lambda *a, **kw: nullcontext(Mock()))
    monkeypatch.setattr(reader_module, "read_page", read)
    async with Engine(browser=chrome, cache=NullCache(), gate=SchemeGate()) as engine:
        reader = engine.browser_reader
        monkeypatch.setattr(reader, "page", tab)
        deadline = time.monotonic() + 10
        with glance():
            async with asyncio.TaskGroup() as group:
                group.create_task(reader.read(URL, ScrapeOptions(), deadline))
                await first.wait()
                group.create_task(reader.read(URL + "/second", ScrapeOptions(), deadline))
                async with asyncio.timeout(1):
                    await second.wait()
                group.create_task(reader.read(URL + "/third", ScrapeOptions(), deadline))
                peer = group.create_task(reader.read(other, ScrapeOptions(), deadline))
                try:
                    async with asyncio.timeout(1):
                        await peer
                    assert set(opened) == {URL, URL + "/second", other}
                finally:
                    release.set()


@pytest.mark.parametrize(
    ("case", "ordered"),
    [
        ("batch", True),
        ("ranked", True),
        ("prefetched", False),
        ("single", False),
        ("original", False),
    ],
)
async def test_only_ordered_reads_keep_the_turn_until_dispatch(
    monkeypatch: pytest.MonkeyPatch, case: str, ordered: bool
) -> None:
    fetch = Mock(return_value=nullcontext(Mock()))
    monkeypatch.setattr(reader_module, "BrowserFetch", fetch)
    monkeypatch.setattr(reader_module, "read_page", AsyncMock(return_value=ScrapeResult(page(URL))))
    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        reader = engine.browser_reader
        monkeypatch.setattr(reader, "page", lambda: nullcontext((Mock(spec=Page), None)))
        with ExitStack() as scope:
            if case in {"batch", "prefetched"}:
                scope.enter_context(request_scope("batch"))
            if case != "single":
                scope.enter_context(glance())
            if case == "original":
                scope.enter_context(original_public(lambda _: True))
            if case == "ranked":
                scope.callback(host_place.reset, host_place.set(Place(object(), 0)))
            prefetched = Mock(spec=RawResource) if case == "prefetched" else None
            async with reader._queue.turn("example.test"):
                task = asyncio.create_task(
                    reader.read(URL, ScrapeOptions(), time.monotonic() + 10, prefetched=prefetched)
                )
                await asyncio.sleep(0)
                waiting = not task.done()
            await task
        assert waiting == ordered
        assert callable(fetch.call_args.kwargs["release_turn"]) == ordered
