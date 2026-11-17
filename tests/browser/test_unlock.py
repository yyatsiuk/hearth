"""Unlock and passes against real Chrome and the local fixture's check page.

The test plays the person: it presses the fixture's own button through its page handle.
hearth itself never touches the page. Tests that show a window run only when
HEARTH_VISIBLE_TESTS=1, so the ordinary browser suite never puts a window on screen.
"""

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from tests.browser.test_focus import _state

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.unlock_window import ChromeWindow, chrome_window
from hearth.models import Document, ScrapeOptions
from hearth.passes import PassStore, StoredCookie
from hearth.policy import PolicyGate
from hearth.unlock import UnlockDeps, Window, unlock

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(sys.platform != "darwin", reason="unlock is macOS-only"),
]
visible = pytest.mark.skipif(
    os.environ.get("HEARTH_VISIBLE_TESTS") != "1",
    reason="shows a Chrome window; run with HEARTH_VISIBLE_TESTS=1",
)
HIDDEN = {"active": False, "frontmost": False, "windows": 0}


def _store_pass(value: str) -> None:
    expires = datetime.now(UTC).timestamp() + 1800
    cookie = StoredCookie("fixture_clearance", value, "127.0.0.1", expires=expires)
    PassStore().save("127.0.0.1", [], [cookie])


async def _read_hidden(engine: Engine, url: str) -> tuple[Document, list[dict[str, object]]]:
    """Read the page while sampling the reader's Chrome: it must never show or take focus."""
    task = asyncio.create_task(engine.scrape(url))
    states: list[dict[str, object]] = []
    while not task.done():
        pid = engine.browser.pid
        if pid is not None:
            states.append(await asyncio.to_thread(_state, pid))
        await asyncio.sleep(0.1)
    return await task, states


async def test_a_stored_pass_reads_the_page_and_a_stale_one_is_removed(
    fixture_server: str,
) -> None:
    _store_pass("ok")
    async with Engine() as engine:
        document, states = await _read_hidden(engine, f"{fixture_server}/gate/one")
        assert document.status == "ok", document.block
        assert "Gated article /gate/one" in document.markdown
        assert all(state == HIDDEN for state in states), states
        (refreshed,) = PassStore().list()
        assert refreshed.last_used is not None
        # Chrome kept the host-only cookie host-only through add_cookies and cookies().
        assert [c.domain for c in refreshed.cookies] == ["127.0.0.1"]

        _store_pass("forged")
        stale = await engine.scrape(f"{fixture_server}/gate/two", ScrapeOptions(fresh=True))
    assert stale.status == "blocked" and stale.block is not None
    assert stale.block.kind == "cloudflare_challenge"
    assert "pass for 127.0.0.1 expired and was removed" in stale.block.suggestion
    assert f"hearth unlock {fixture_server}/gate/two" in stale.block.suggestion
    assert PassStore().list() == ()


class Person:
    """Presses the fixture's button after a moment, as a person passing the check would."""

    def __init__(self, press: bool) -> None:
        self.press = press
        self.states: list[dict[str, object]] = []

    @asynccontextmanager
    async def window(self, url: str) -> AsyncIterator[Window]:
        async with chrome_window(url, PolicyGate(Settings())) as opened:
            task = asyncio.create_task(self._act(opened))
            try:
                yield opened
            finally:
                task.cancel()

    async def _act(self, opened: ChromeWindow) -> None:
        await asyncio.sleep(1.5)
        assert opened.pid is not None
        self.states.append(await asyncio.to_thread(_state, opened.pid))
        if self.press:
            await opened.page.click("#pass")


def _deps(engine: Engine, person: Person, said: list[str]) -> UnlockDeps:
    return UnlockDeps(
        gate=PolicyGate(Settings()),
        store=PassStore(),
        read=lambda url: engine.scrape(url, ScrapeOptions(fresh=True)),
        window=person.window,
        say=said.append,
    )


@visible
async def test_unlock_stores_a_pass_that_ordinary_reads_then_use(fixture_server: str) -> None:
    person, said = Person(press=True), []
    async with Engine() as engine:
        code = await unlock(f"{fixture_server}/gate/one", 60, _deps(engine, person, said))
        assert code == 0, said
        # The window was shown and in front while the person worked in it.
        assert person.states and person.states[0]["windows"] and person.states[0]["frontmost"]
        assert "A Chrome window opened on 127.0.0.1" in said[0]
        assert "Status: ok" in said[1] and "Gated article" in said[1]
        assert said[2].startswith("Pass stored for 127.0.0.1; it expires ")
        assert len(PassStore().list()) == 1

        document, states = await _read_hidden(engine, f"{fixture_server}/gate/two")
    assert document.status == "ok"
    assert "Gated article /gate/two" in document.markdown
    assert all(state == HIDDEN for state in states), states


@visible
async def test_unlock_that_times_out_stores_nothing(fixture_server: str) -> None:
    person, said = Person(press=False), []
    async with Engine() as engine:
        code = await unlock(f"{fixture_server}/gate/one", 4, _deps(engine, person, said))
    assert code == 1
    assert said[-1].startswith("No pass: the page did not show its content within")
    assert PassStore().list() == ()
