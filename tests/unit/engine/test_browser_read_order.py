"""Navigation can replace the document between settling and snapshot capture."""

import time
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error, Page

from hearth import registry
from hearth.engine import Engine, router
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.settle import SettleResult
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate

URL = "https://example.org/guide"


@pytest.mark.parametrize("destroyed", [0, 1, 2], ids=["late-hook", "replacement", "retry-limit"])
async def test_capture_retries_the_whole_observation_once(
    monkeypatch: pytest.MonkeyPatch, destroyed: int
) -> None:
    events: list[str] = []
    page = Mock(spec=Page, url=URL)
    page.evaluate.return_value = {}
    snapshot = PageSnapshot(URL, URL, Node("main", text="Fixture guide"))
    gate = SchemeGate()
    reader = BrowserFetch(page, gate, URL)

    async def settle(*args: object, **kwargs: object) -> SettleResult:
        events.append("settle")
        return SettleResult(1, frozenset())

    async def hook(*args: object, **kwargs: object) -> None:
        events.append("hook")

    async def capture(*args: object, **kwargs: object) -> PageSnapshot:
        events.append("capture")
        if events.count("capture") <= destroyed:
            raise Error("Execution context was destroyed")
        return snapshot

    monkeypatch.setattr(router, "navigate", AsyncMock(return_value=None))
    monkeypatch.setattr(router, "settle", settle)
    monkeypatch.setattr(router, "capture", capture)
    monkeypatch.setattr(router, "BrowserFetch", lambda *a, **kw: nullcontext(reader))
    monkeypatch.setattr(registry, "loaded", lambda: registry.EMPTY)
    async with Engine(gate=gate, cache=NullCache(), passes=None) as engine:
        monkeypatch.setattr(engine, "_browser_page", lambda: nullcontext((page, None)))
        # The engine already exists when an offer supplies its hook.
        hooks = registry.PageHooks(before_snapshot=(hook,))
        monkeypatch.setattr(registry, "loaded", lambda: registry.Registry(hooks=hooks))
        read = engine._browser_scrape(URL, ScrapeOptions(), time.monotonic() + 5)
        if destroyed == 2:
            with pytest.raises(Error, match="Execution context was destroyed"):
                await read
        else:
            assert (await read).snapshot is snapshot

    assert events == ["settle", "hook", "capture"] * (2 if destroyed else 1)
    assert page.wait_for_load_state.await_count == (1 if destroyed else 0)
