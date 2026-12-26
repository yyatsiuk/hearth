"""A hidden read must never take focus from the person's app or show them a window."""

import asyncio

import pytest
from tests.support.screenless_chrome import needs_the_app
from tests.support.window_state import HIDDEN, needs_hidden_window, window_state

from hearth.config import Settings
from hearth.egress.bridge import ProxyBridge
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.challenge.browser import open_recovery_browser
from hearth.policy.gate import PolicyGate

pytestmark = [pytest.mark.browser, needs_hidden_window, needs_the_app]


async def test_page_renders_without_activating_chrome_or_showing_a_window() -> None:
    manager = ChromeManager()
    try:
        async with manager.page() as page:
            pid = manager._pid
            assert pid is not None
            await page.set_content("<main><p>Rendered in the background</p></main>")
            # Background pages still render: visible to the page, frames and observers run.
            assert await page.evaluate("document.visibilityState") == "visible"
            assert "Headless" not in await page.evaluate("navigator.userAgent")
            assert await page.evaluate(
                "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(1))))"
            )
            states = []
            for _ in range(4):
                states.append(await asyncio.to_thread(window_state, pid))
                await asyncio.sleep(0.15)
    finally:
        await manager.close()
    assert all(state == HIDDEN for state in states), states


async def test_recovery_browser_stays_hidden() -> None:

    async with (
        ProxyBridge(PolicyGate(Settings())) as bridge,
        open_recovery_browser(bridge.proxy) as browser,
    ):
        info = await browser.cdp.send("SystemInfo.getProcessInfo")
        pid = next(p["id"] for p in info["processInfo"] if p["type"] == "browser")
        states = []
        for _ in range(4):
            states.append(await asyncio.to_thread(window_state, pid))
            await asyncio.sleep(0.15)
    assert all(state == HIDDEN for state in states), states
