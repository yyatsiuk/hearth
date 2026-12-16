"""A hidden read must never take focus from the person's app (macOS AppKit state)."""

import asyncio
import json
import subprocess
import sys

import pytest

from hearth.config import Settings
from hearth.egress.bridge import ProxyBridge
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.challenge.browser import open_recovery_browser
from hearth.policy.gate import PolicyGate

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(sys.platform != "darwin", reason="Application focus is macOS state"),
]

# Reads the launched Chrome's activation, the frontmost app and its on-screen windows.
_STATE = """ObjC.import('AppKit'); ObjC.import('CoreGraphics');
function run(argv) {
    const pid = parseInt(argv[0]);
    const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(pid);
    const front = $.NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier;
    const windows = ObjC.deepUnwrap(ObjC.castRefToObject(
        $.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly, 0)));
    return JSON.stringify({
        active: !app.isNil() && app.active,
        frontmost: front === pid,
        windows: windows.filter(w => w.kCGWindowOwnerPID === pid && w.kCGWindowLayer === 0)
            .length,
    });
}"""


def _state(pid: int) -> dict[str, object]:
    result = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", _STATE, str(pid)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
        encoding="utf-8",
    )
    return json.loads(result.stdout)


async def test_page_renders_without_activating_chrome_or_showing_a_window() -> None:
    manager = ChromeManager()
    try:
        async with manager.page() as page:
            pid = manager._pid
            assert pid is not None
            await page.set_content("<main><p>Rendered in the background</p></main>")
            # Background pages still render: visible to the page, frames and observers run.
            assert await page.evaluate("document.visibilityState") == "visible"
            assert await page.evaluate(
                "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(1))))"
            )
            states = []
            for _ in range(4):
                states.append(await asyncio.to_thread(_state, pid))
                await asyncio.sleep(0.15)
    finally:
        await manager.close()
    assert all(state == {"active": False, "frontmost": False, "windows": 0} for state in states), (
        states
    )


async def test_recovery_browser_stays_hidden() -> None:

    async with (
        ProxyBridge(PolicyGate(Settings())) as bridge,
        open_recovery_browser(bridge.proxy) as browser,
    ):
        info = await browser.cdp.send("SystemInfo.getProcessInfo")
        pid = next(p["id"] for p in info["processInfo"] if p["type"] == "browser")
        states = []
        for _ in range(4):
            states.append(await asyncio.to_thread(_state, pid))
            await asyncio.sleep(0.15)
    assert all(state == {"active": False, "frontmost": False, "windows": 0} for state in states), (
        states
    )
