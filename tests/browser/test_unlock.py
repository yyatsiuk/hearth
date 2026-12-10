"""Unlock and passes against real Chrome and the local fixture's check page.

The unlock window is an ordinary Chrome that nothing drives, so the fixture's check page
passes itself after a moment, as a person would. The test that shows that window runs only
when HEARTH_VISIBLE_TESTS=1, so the ordinary browser suite never puts a window on screen.
"""

import asyncio
import os
import sys
from datetime import UTC, datetime

import pytest
from tests.browser.test_focus import _state

from hearth.config import Settings, UnlockSettings
from hearth.engine import Engine
from hearth.engine.browser.passes import PassStore, StoredCookie
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.unlock.agent import Unlocks
from hearth.unlock.plain_window import plain_window
from hearth.unlock.session import UnlockDeps, unlock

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


async def _read_hidden(
    engine: Engine, url: str, options: ScrapeOptions | None = None
) -> tuple[Document, list[dict[str, object]]]:
    """Read the page while sampling the reader's Chrome: it must never show or take focus."""
    task = asyncio.create_task(engine.scrape(url, options))
    states: list[dict[str, object]] = []
    while not task.done():
        pid = engine.browser._pid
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


@visible
@pytest.mark.parametrize("gate", ["/gate/auto", "/gate/button/auto"])
async def test_unlock_in_an_ordinary_window_stores_a_pass_the_reader_uses(
    fixture_server: str,
    gate: str,
) -> None:
    said: list[str] = []
    async with Engine() as engine:
        deps = UnlockDeps(
            gate=PolicyGate(Settings()),
            store=PassStore(),
            # As `hearth unlock` reads (cli_unlock._read): the ordinary reader alone. The
            # recovery browser, on by default, would pass this fixture's check by itself.
            read=lambda url: engine.scrape(url, ScrapeOptions(fresh=True, browser_recovery=False)),
            window=plain_window,
            say=said.append,
        )
        # The fixture's cookie is no check vendor's, so the window ends by the time limit.
        url = fixture_server + gate
        first = await deps.read(url)
        assert first.status == "blocked" and first.block
        assert f"hearth unlock {url}" in first.block.suggestion
        code = await unlock(url, 6, deps)
        assert code == 0, said
        assert "hearth does not control it" in said[0]
        assert "The window left 1 cookie(s) for 127.0.0.1: fixture_clearance." in said
        assert any("Status: ok" in line and "Gated article" in line for line in said)
        assert len(PassStore().list()) == 1

        # A second URL proves the subsequent ordinary read really sent the cookie.
        next_url = url.removesuffix("auto") + "next"
        document, states = await _read_hidden(engine, next_url)
    assert document.status == "ok"
    assert f"Gated article {gate.removesuffix('auto')}next" in document.markdown
    assert all(state == HIDDEN for state in states), states


@visible
async def test_an_agent_unlock_opens_the_window_and_its_pass_reads_the_site(
    fixture_server: str,
) -> None:
    # The daemon's side of the `unlock` tool, with the real window and no notification. The
    # fixture's cookie is no check vendor's, so the window ends by its time limit.
    settings = Settings(unlock=UnlockSettings(timeout_s=6, notify=False))
    unlocks = Unlocks(PolicyGate(settings))
    url = f"{fixture_server}/gate/auto"
    job = await unlocks.start(url, "127.0.0.1")
    assert not isinstance(job, str), job
    assert await unlocks.wait(job, 0.5) is None and unlocks.running  # still open: call again
    finished = await unlocks.wait(job, 60)
    assert finished is not None and finished.made is not None, finished
    assert [c.name for c in finished.made.cookies] == ["fixture_clearance"]
    assert not unlocks.running
    async with Engine() as engine:
        options = ScrapeOptions(fresh=True, browser_recovery=False)
        document, states = await _read_hidden(engine, f"{fixture_server}/gate/next", options)
    assert document.status == "ok" and "Gated article /gate/next" in document.markdown
    assert all(state == HIDDEN for state in states), states
