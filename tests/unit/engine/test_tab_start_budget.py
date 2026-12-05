"""A one-second read has a 0.2 s reserve and a 0.3 s minimum to start."""

import asyncio
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import BrowserContext, Page

from hearth.engine import Engine
from hearth.engine.browser import page_read, reader
from hearth.engine.browser.navigation_check import PendingCheck
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.fake_engine import page
from tests.unit.engine.test_single_queue_budget import URL, Clock


@pytest.mark.parametrize(("remaining", "setup"), [(0.299, 0.0), (0.301, 0.0), (0.4, 0.15)])
async def test_time_left_when_a_tab_is_granted(
    monkeypatch: pytest.MonkeyPatch, remaining: float, setup: float
) -> None:
    clock = Clock(monkeypatch)
    tab = Mock(spec=Page)
    tab.goto.return_value = None
    context = AsyncMock(spec=BrowserContext)

    def open_tab() -> Page:
        clock.now += setup
        return tab

    context.new_page.side_effect = open_tab
    found = PendingCheck(page(URL), PageSnapshot(URL, URL, Node("main", text="Fixture content")))
    monkeypatch.setattr(page_read, "read_at_once", AsyncMock(return_value=found))
    fetch = Mock(raw=None, failure=None)
    monkeypatch.setattr(reader, "BrowserFetch", lambda *a, **kw: nullcontext(fetch))
    async with Engine(cache=NullCache(), gate=SchemeGate()) as engine:
        make_context = AsyncMock(return_value=context)
        monkeypatch.setattr(engine.browser, "_context", make_context)
        lock = engine.browser._lock
        acquire = lock.acquire
        queued = asyncio.Event()

        async def join() -> bool:
            queued.set()
            return await acquire()

        async with lock:
            monkeypatch.setattr(lock, "acquire", join)
            task = asyncio.create_task(
                engine.scrape(URL, ScrapeOptions(timeout_s=1, browser_http=False, fallback=False))
            )
            await queued.wait()
            clock.now += 1 - remaining
        result = await task
    if remaining < 0.3:
        make_context.assert_not_awaited()
        context.new_page.assert_not_awaited()
    if remaining - setup < 0.3:
        tab.goto.assert_not_awaited()
        assert result.block and result.block.kind == "timeout"
        assert (
            result.block.evidence
            == f"Waited {1 - remaining:.1f} s for a free reader. The page was never requested."
        )
        assert result.block.suggestion == "Retry this page, or send several pages in a batch."
    else:
        tab.goto.assert_awaited_once()
        assert result.ok
