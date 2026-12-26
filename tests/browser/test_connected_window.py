"""What the store copy tells its window in a real Chrome, and how it connects without a click."""

import asyncio
import json
import zipfile
from pathlib import Path

import pytest
from mcp.types import CallToolResult
from playwright.async_api import async_playwright
from tests.browser.test_connected_any_site import profile as profile  # noqa: PLC0414
from tests.browser.test_connected_read import Driver, Handler, browser_driver, cli_read
from tests.browser.test_connected_read import signed_in_site as signed_in_site  # noqa: PLC0414
from tests.browser.test_connected_store import ON, unpacked_id, wait_any_site
from tests.support.connected_update import stop_fixture_daemon
from tests.support.platform import needs_connected_browser

from hearth.config.daemon_paths import paths
from hearth.connected_browser import package
from hearth.connected_browser.install import install
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running
from hearth.mcp import server as mcp_server

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]


def store_copy(root: Path) -> Path:
    folder = root / "store-copy"
    with zipfile.ZipFile(package.build(root / "dist")) as archive:
        archive.extractall(folder)
    return folder


async def send(driver: Driver, kind: str) -> dict:
    return await driver.command("message", message={"type": kind})


async def until(driver: Driver, kind: str = "status", **expected: object) -> dict:
    async with asyncio.timeout(20):
        while True:
            state = await send(driver, kind)
            if all(state[key] == value for key, value in expected.items()):
                return state
            await asyncio.sleep(0.2)


def show(situation: int, state: dict) -> None:
    print(f"SITUATION {situation}: {json.dumps(state, sort_keys=True)}", flush=True)


async def test_the_window_is_told_each_situation_and_connects_by_itself(
    profile: Path, signed_in_site: str
) -> None:
    folder = store_copy(profile.parent)
    store_id = unpacked_id(folder)
    (paths().home / "config.toml").write_text(ON, encoding="utf-8")
    try:
        async with browser_driver(folder, profile, signed_in_site, extension_id=store_id) as driver:
            # Chrome knows no native host: hearth is not set up for it.
            state = await send(driver, "look")
            assert (state["problem"], state["connected"]) == ("missing", False), state
            assert await driver.command("badge") == ""
            assert not state["connecting"]
            show(1, state)

            # The host runs, and no hearth daemon answers it.
            install(paths(), profile, store_id=store_id)
            state = await send(driver, "look")
            assert (state["problem"], state["connected"]) == ("silent", False), state
            assert await driver.command("badge") == ""
            show(2, state)

            await ensure_running()
            state = await until(driver, "look", connected=True)
            assert state["problem"] == "" and state["anySite"], state
            assert await driver.command("badge") == "" and not state["connecting"]
            # All sites came with the installation: nothing is left to choose.
            assert state["allSites"] and not state["sitesChosen"], state
            await wait_any_site(True)
            assert state["reading"] is None and state["lastAttempt"] is None
            assert await driver.command("badge") == ""
            show(4, state)

            read = asyncio.create_task(cli_read(signed_in_site + "/restart-hold", connected=True))
            assert await asyncio.to_thread(Handler.holding.wait, 20)
            state = await send(driver, "look")
            assert state["reading"] == "127.0.0.1", state
            show(6, state)
            Handler.release.set()
            assert (await read).ok
            state = await until(driver, reading=None)
            returned = state["lastAttempt"]
            assert returned["host"] == "127.0.0.1" and returned["at"] > 0 and returned["ok"], state
            assert "restart-hold" not in json.dumps([await driver.command("stored"), state])
            # No session cookie in this profile: the site answers 401.
            assert not (await cli_read(signed_in_site + "/protected", connected=True)).ok
            failed = (await send(driver, "status"))["lastAttempt"]
            assert (failed["ok"], failed["reason"]) == (False, "refused"), failed

            await driver.command("disconnect")
            for _ in range(3):
                state = await send(driver, "look")
                assert state["paused"] and not state["connected"] and state["problem"] == ""
                await asyncio.sleep(0.5)
            async with ServiceClient() as client:
                assert not (await client.request("GET", "/v1/browser/status"))["connected"]
            assert await driver.command("badge") == ""
            show(7, state)
    finally:
        await stop_fixture_daemon()


@pytest.mark.parametrize("copy", ["store", "folder"])
async def test_only_the_store_copy_opens_its_welcome_tab_once(profile: Path, copy: str) -> None:
    root = profile.parent
    folder = store_copy(root) if copy == "store" else install(paths(), profile)
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            root / "welcome-profile",
            channel="chromium",
            headless=True,
            args=[f"--load-extension={folder}", "--use-mock-keychain"],
            ignore_default_args=["--disable-extensions"],
        )
        try:

            def welcomes() -> list:
                return [p for p in context.pages if p.url.endswith("/popup.html?welcome")]

            await asyncio.sleep(2)
            assert len(welcomes()) == (1 if copy == "store" else 0), [p.url for p in context.pages]
            if copy == "folder":
                return
            page = welcomes()[0]
            ask = "chrome.runtime.sendMessage({type:'status'}).then(r => r ?? null, () => null)"
            assert (await page.evaluate(ask))["storeCopy"] is True
            # Any other address of the same page is still refused.
            other = await context.new_page()
            await other.goto(page.url.replace("?welcome", "?other"))
            assert await other.evaluate(ask) is None
            # A reload is an update to Chrome, not a first install.
            await page.evaluate("setTimeout(() => chrome.runtime.reload(), 100)")
            await asyncio.sleep(3)
            assert welcomes() == []
        finally:
            await context.close()


async def test_an_agent_reads_a_single_allowed_site_and_no_other(
    profile: Path, signed_in_site: str
) -> None:
    """What `hearth browser access on` writes, with one site chosen and no allow_mcp."""
    folder = store_copy(profile.parent)
    store_id = unpacked_id(folder)
    (paths().home / "config.toml").write_text(ON, encoding="utf-8")
    other = signed_in_site.replace("127.0.0.1", "localhost")

    async def agent_read(url: str) -> CallToolResult:
        result = await mcp_server.server.call_tool("scrape", {"url": url, "browser": "connected"})
        assert isinstance(result, CallToolResult)
        return result

    install(paths(), profile, store_id=store_id)
    try:
        await ensure_running()
        async with browser_driver(folder, profile, signed_in_site, extension_id=store_id) as driver:
            await until(driver, "look", connected=True, connecting=False)
            await driver.command("chooseSitesInstead")
            await driver.command("grant")
            read = await agent_read(signed_in_site + "/frames")
            assert not read.is_error and "Session-only sentence" in read.content[0].text, read
            hits = Handler.hits.count("/frames")
            refused = await agent_read(other + "/frames")
            assert "Session-only sentence" not in refused.model_dump_json()
            assert Handler.hits.count("/frames") == hits
            state = await send(driver, "status")
            assert not state["allSites"] and state["anySite"], state
    finally:
        await stop_fixture_daemon()
