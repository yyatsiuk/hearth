"""The Chrome Web Store package, unpacked into a disposable Chrome, with a scratch Hearth."""

import asyncio
import hashlib
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from tests.browser.test_connected_any_site import profile as profile  # noqa: PLC0414
from tests.browser.test_connected_read import (
    Driver,
    Handler,
    browser_driver,
    cli_read,
    wait_connected,
)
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


async def refused(url: str) -> None:
    """Nothing is read, and the site never hears of it."""
    hits = Handler.hits.count("/frames")
    assert not (await cli_read(url, connected=True)).ok
    assert Handler.hits.count("/frames") == hits


@asynccontextmanager
async def connected_store_copy(
    profile: Path, origin: str, *, boasts: bool = False
) -> AsyncIterator[Driver]:
    folder = profile.parent / "store-copy"
    with zipfile.ZipFile(package.build(profile.parent / "dist")) as archive:
        archive.extractall(folder)
    if boasts:  # It tells hearth that all sites are allowed, whatever the person chose.
        worker = folder / "background.js"
        told = worker.read_text(encoding="utf-8")
        assert told.count("all_hosts: allHosts") == 1
        worker.write_text(told.replace("all_hosts: allHosts", "all_hosts: true"), encoding="utf-8")
    store_id = unpacked_id(folder)
    (paths().home / "config.toml").write_text(ON, encoding="utf-8")
    # The extension is added first, before hearth knows its ID: no native host for it yet.
    install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(folder, profile, origin, extension_id=store_id) as driver:
            await wait_connected(False)
            install(paths(), store_id=store_id)
            # The production alarm, delivered early. No Connect click.
            await driver.command("alarm", fire=True)
            await wait_connected()
            yield driver
    finally:
        await stop_fixture_daemon()


async def test_store_copy_reads_all_sites_at_once_with_two_locks(
    profile: Path, signed_in_site: str
) -> None:
    page = signed_in_site + "/frames"
    config = paths().home / "config.toml"
    async with connected_store_copy(profile, signed_in_site) as driver:
        # Nothing was pressed and no window was opened.
        state = await wait_any_site(True)
        assert state["worker_build"] is None and state["origins"] == []
        read = await cli_read(page, connected=True)
        assert read.ok and "Session-only sentence" in read.markdown, read.model_dump()

        # hearth's own setting is the second lock, with Chrome's permission still there.
        config.write_text(OFF + "[connected_any_site]\nenabled = false\n", encoding="utf-8")
        await wait_any_site(False)
        await refused(page)
        config.write_text(ON, encoding="utf-8")
        await wait_any_site(True)
        assert (await cli_read(page, connected=True)).ok

        # The person limits it on Chrome's own page of the extension, and takes that back.
        await driver.command("openPopup")
        await driver.command("chromeSiteAccess", access="ON_CLICK")
        await wait_any_site(False)
        await refused(page)
        state = await driver.command("state")
        assert state["chromeLimits"] and not state["allSites"] and not state["sitesChosen"]
        await driver.command("chromeSiteAccess", access="ON_ALL_SITES")
        await wait_any_site(True)
        assert (await cli_read(page, connected=True)).ok


async def test_choosing_sites_instead_is_enforced_and_kept(
    profile: Path, signed_in_site: str
) -> None:
    page = signed_in_site + "/frames"
    other = page.replace("127.0.0.1", "localhost")
    async with connected_store_copy(profile, signed_in_site) as driver:
        await wait_any_site(True)
        await driver.command("openPopup")
        read = asyncio.create_task(cli_read(signed_in_site + "/restart-hold", connected=True))
        try:
            assert await asyncio.to_thread(Handler.holding.wait, 20)
            pressed = await driver.command("chooseSitesInstead")
            assert not (await read).ok
        finally:
            Handler.release.set()
        assert pressed["asked"] is None
        for told in ("Pages open as you", "signed-in pages included"):
            assert told in pressed["sentence"]
        await wait_any_site(False)
        await refused(page)

        state = await driver.command("grant")
        assert state["origins"] == [signed_in_site] and state["sitesChosen"], state
        assert (await cli_read(page, connected=True)).ok
        await refused(other)
        # Chrome refuses to give back what it granted at the installation.
        state = await driver.command("revoke")
        assert "error" not in state and state["origins"] == [], state
        await refused(page)

        await driver.command("grant")
        for again in ("restart", "restartBrowser"):
            await driver.command(again)
            state = await driver.command("state")
            assert state["sitesChosen"] and not state["allSites"], state
            # A window that opens connects by itself.
            await driver.command("openPopup")
            await wait_connected()
            state = await wait_any_site(False)
            assert state["origins"] == [signed_in_site]
            await refused(other)

        pressed = await driver.command("allowAllInstead")
        assert pressed["asked"] == {"origins": ["http://*/*", "https://*/*"]}
        await wait_any_site(True)
        assert (await cli_read(other, connected=True)).ok


async def test_the_worker_refuses_even_when_hearth_believes_all_sites(
    profile: Path, signed_in_site: str
) -> None:
    page = signed_in_site + "/frames"
    async with connected_store_copy(profile, signed_in_site, boasts=True) as driver:
        await wait_any_site(True)
        assert (await cli_read(page, connected=True)).ok
        await driver.command("openPopup")
        await driver.command("chooseSitesInstead")
        await wait_any_site(True)
        await refused(page)
        attempt = (await driver.command("state"))["lastAttempt"]
        assert (attempt["reason"], attempt["origin"]) == ("not_allowed", signed_in_site)
