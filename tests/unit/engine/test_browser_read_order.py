"""Navigation can replace the document between settling and snapshot capture."""

import time
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error, Page

from hearth import registry
from hearth.engine import Engine
from hearth.engine.browser import page_read
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.settle import SettleResult
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.script_session import answering

URL = "https://example.org/guide"


@pytest.mark.parametrize(
    "destroyed", [0, 1, 2, 3], ids=["late-hook", "replacement", "twice", "retry-limit"]
)
async def test_capture_retries_the_whole_observation_at_most_twice(
    monkeypatch: pytest.MonkeyPatch, destroyed: int
) -> None:
    events: list[str] = []
    page = Mock(spec=Page, url=URL)
    page.context = answering(lambda _: {})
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

    monkeypatch.setattr(page_read, "navigate", AsyncMock(return_value=None))
    monkeypatch.setattr(page_read, "settle", settle)
    monkeypatch.setattr(page_read, "capture", capture)
    monkeypatch.setattr(
        "hearth.engine.browser.reader.BrowserFetch", lambda *a, **kw: nullcontext(reader)
    )
    monkeypatch.setattr(registry, "loaded", lambda: registry.EMPTY)
    async with Engine(gate=gate, cache=NullCache(), passes=None) as engine:
        monkeypatch.setattr(engine.browser_reader, "page", lambda: nullcontext((page, None)))
        # The engine already exists when an offer supplies its hook.
        hooks = registry.PageHooks(before_snapshot=(hook,))
        monkeypatch.setattr(registry, "loaded", lambda: registry.Registry(hooks=hooks))
        read = engine.browser_reader.read(URL, ScrapeOptions(), time.monotonic() + 5)
        if destroyed == 3:
            with pytest.raises(Error, match="kept reloading"):
                await read
        else:
            assert (await read).snapshot is snapshot

    assert events == ["settle", "hook", "capture"] * min(destroyed + 1, 3)
    assert page.wait_for_load_state.await_count == min(destroyed, 2)
