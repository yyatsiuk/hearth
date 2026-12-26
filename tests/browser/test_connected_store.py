"""The Chrome Web Store package, unpacked into a disposable Chrome, with a scratch Hearth."""

import asyncio
import hashlib
import zipfile
from pathlib import Path

import pytest
from tests.browser.test_connected_any_site import profile as profile  # noqa: PLC0414
from tests.browser.test_connected_read import Handler, browser_driver, cli_read, wait_connected
from tests.browser.test_connected_read import signed_in_site as signed_in_site  # noqa: PLC0414
from tests.support.connected_update import stop_fixture_daemon
from tests.support.platform import needs_connected_browser

from hearth.config.daemon_paths import paths
from hearth.connected_browser import package
from hearth.connected_browser.install import install
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]
OFF = "[fallback.firecrawl]\nenabled = false\n"
ON = OFF + '[connected_any_site]\nenabled = true\nallow_protected = ["127.0.0.1", "localhost"]\n'


def unpacked_id(folder: Path) -> str:
    """Chrome's ID for an unpacked folder without a key: its path's hash in the letters a-p."""
    digest = hashlib.sha256(str(folder).encode()).hexdigest()[:32]
    return "".join(chr(ord("a") + int(letter, 16)) for letter in digest)


async def wait_any_site(active: bool) -> dict:
    async with ServiceClient() as client, asyncio.timeout(45):
        while True:
            state = await client.request("GET", "/v1/browser/status")
            if state["connected"] and state["any_site_active"] is active:
                return state
            await asyncio.sleep(0.1)


async def test_store_copy_connects_reads_and_loses_access(
    profile: Path, signed_in_site: str
) -> None:
    folder = profile.parent / "store-copy"
    with zipfile.ZipFile(package.build(profile.parent / "dist")) as archive:
        archive.extractall(folder)
    store_id = unpacked_id(folder)
    config = paths().home / "config.toml"
    config.write_text(ON, encoding="utf-8")
    page = signed_in_site + "/frames"
    # The extension is added first, before hearth knows its ID: no native host for it yet.
    install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(folder, profile, signed_in_site, extension_id=store_id) as driver:
            await wait_connected(False)
            install(paths(), store_id=store_id)
            # The production alarm, delivered early. No Connect click.
            await driver.command("alarm", fire=True)
            await wait_connected()
            state = await wait_any_site(False)
            assert state["worker_build"] is None and state["origins"] == []
            assert not (await cli_read(page, connected=True)).ok
            assert "/frames" not in Handler.hits

            await driver.command("openPopup")
            pressed = await driver.command("pressAllSites")
            assert pressed["asked"] == {"origins": ["http://*/*", "https://*/*"]}
            for told in ("Pages open as you", "signed-in pages included"):
                assert told in pressed["sentence"]
            await wait_any_site(True)
            read = await cli_read(page, connected=True)
            assert read.ok and "Session-only sentence" in read.markdown, read.model_dump()

            # hearth's own setting is the second lock, with Chrome's permission still granted.
            config.write_text(OFF + "[connected_any_site]\nenabled = false\n", encoding="utf-8")
            await wait_any_site(False)
            assert not (await cli_read(page, connected=True)).ok
            config.write_text(ON, encoding="utf-8")
            await wait_any_site(True)
            assert (await cli_read(page, connected=True)).ok

            await driver.command("removeAllSites")
            await wait_any_site(False)
            hits = Handler.hits.count("/frames")
            assert not (await cli_read(page, connected=True)).ok
            assert Handler.hits.count("/frames") == hits
    finally:
        await stop_fixture_daemon()
