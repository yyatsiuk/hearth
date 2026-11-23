"""Chrome's real startup, native-port loss, idle expiry and owner Disconnect."""

import asyncio
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import psutil
import pytest
from tests.browser.test_connected_read import Driver, browser_driver, cli_read
from tests.browser.test_connected_read import signed_in_site as signed_in_site  # noqa: PLC0414 - fixture
from tests.support.connected_update import stage_variant, stop_fixture_daemon

from hearth.connected_browser import install as staging
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running, stop_daemon
from hearth.daemon.paths import paths

pytestmark = pytest.mark.browser


def configure(enabled: bool, *, startup: bool = True) -> None:
    def flag(value: bool) -> str:
        return str(value).lower()

    (paths().home / "config.toml").write_text(
        f"[connected_keepalive]\nenabled = {flag(enabled)}\n"
        f"[connected_startup]\nenabled = {flag(startup)}\n"
        "[connected_session]\nidle_minutes = 1\n"
    )


async def wait_state(**expected: object) -> dict:
    async with ServiceClient() as client, asyncio.timeout(35):
        while True:
            state = await client.request("GET", "/v1/browser/status")
            if all(state.get(key) == value for key, value in expected.items()):
                return state
            await asyncio.sleep(0.15)


@asynccontextmanager
async def profile(
    patch: pytest.MonkeyPatch,
    origin: str,
    *,
    enabled: bool = True,
    startup: bool = True,
    count_starts: bool = False,
) -> AsyncIterator[tuple[Driver, Path]]:
    if sys.platform != "darwin" or not shutil.which("node"):
        pytest.skip("Requires macOS Chrome for Testing and Node 22+")
    with tempfile.TemporaryDirectory(prefix="hck-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        patch.setenv("HEARTH_HOME", str(root / "home"))
        chrome = root / f"chrome-{root.name}"
        chrome.mkdir(mode=0o700)
        extension = staging.install(paths(), chrome)
        configure(enabled, startup=startup)
        if count_starts:
            # Record each real native launch and exec it with the same PID in this fixture.
            launcher = extension.parent / "native-host"
            original = launcher.read_text()
            launcher.write_text(
                original.replace(
                    "#!/bin/sh\n",
                    "#!/bin/sh\n" + 'echo "$$" >> ' + shlex.quote(str(root / "starts")) + "\n",
                )
            )
        await ensure_running()
        try:
            async with browser_driver(extension, chrome, origin) as driver:
                yield driver, root
        finally:
            await stop_fixture_daemon()


async def test_no_idle_expiry_and_grant_removal(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site, count_starts=True) as (driver, root):
        await wait_state(connected=True, kept=True)
        await driver.command("grant")
        starts = (root / "starts").read_text()
        await asyncio.sleep(76)  # One full idle minute plus a daemon long poll.
        assert (root / "starts").read_text() == starts
        state = await wait_state(connected=True, kept=True)
        assert state["idle_expires_at"] is None
        page = await cli_read(signed_in_site + "/frames", connected=True)
        assert page.ok and "Session-only sentence" in page.markdown
        await driver.command("revoke")
        denied = await cli_read(signed_in_site + "/frames", connected=True)
        assert denied.status == "blocked" and not denied.markdown


async def test_idle_with_option_off_then_enabled_without_a_click(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site, enabled=False) as (driver, _):
        state = await wait_state(connected=True, kept=False)
        assert state["idle_expires_at"]
        await asyncio.sleep(76)
        await wait_state(connected=False)
        assert not (await driver.command("state"))["connected"]
        await driver.command("alarm", fire=True)
        await asyncio.sleep(2)
        await wait_state(connected=False)
        configure(True)
        assert await driver.command("alarm", fire=True) is not None
        await wait_state(connected=True, kept=True)


async def test_reconnect_after_daemon_restart_without_launching_a_daemon(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site, count_starts=True) as (driver, root):
        await wait_state(connected=True, kept=True)
        await driver.command("grant")
        await _worker_kept(driver)
        starts = root / "starts"
        before = len(starts.read_text().splitlines())
        await stop_daemon()
        started = time.monotonic()
        async with asyncio.timeout(8):
            while len(starts.read_text().splitlines()) == before:  # noqa: ASYNC110 - external process
                await asyncio.sleep(0.05)
        delay = await driver.command("alarm")
        assert 165 <= delay <= 180
        await driver.command("alarm", fire=True)  # Wake during the socket wait.
        await asyncio.sleep(4)
        added = len(starts.read_text().splitlines()) - before
        print(f"Offline {time.monotonic() - started:.1f}s, {added} host start(s), alarm {delay}s.")
        assert added == 1 and not paths().socket.exists()
        await ensure_running()
        state = await wait_state(connected=True, kept=True)
        assert state["origins"] == [signed_in_site]
        assert (await cli_read(signed_in_site + "/frames", connected=True)).ok


async def _worker_kept(driver: Driver) -> None:
    async with asyncio.timeout(20):
        while not (await driver.command("state")).get("kept"):  # noqa: ASYNC110 - external worker
            await asyncio.sleep(0.1)


async def test_reconnect_after_native_host_kill_with_profile_checkbox_only(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site, startup=False, count_starts=True) as (
        driver,
        root,
    ):
        await wait_state(connected=False)
        await driver.command("startupPreference", enabled=True)
        await wait_state(connected=True, kept=True)
        await _worker_kept(driver)
        await driver.command("grant")
        pid = int((root / "starts").read_text().splitlines()[-1])
        proc = psutil.Process(pid)
        assert (
            str(paths().socket) in proc.cmdline()
            and "hearth.connected_browser.native" in proc.cmdline()
        )
        proc.kill()
        async with asyncio.timeout(12):
            while int((root / "starts").read_text().splitlines()[-1]) == pid:  # noqa: ASYNC110
                await asyncio.sleep(0.1)
        await _worker_kept(driver)
        assert (await cli_read(signed_in_site + "/frames", connected=True)).ok


async def test_owner_pause_survives_reload_and_restart_of_daemon(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site) as (driver, _):
        await wait_state(connected=True, kept=True)
        await driver.command("disconnect")
        state = await wait_state(connected=False)
        assert "owner disconnected" in state["keepalive_detail"]
        await stop_daemon()
        await ensure_running()
        await driver.command("reloadCard")
        await driver.command("openPopup")
        await asyncio.sleep(2)
        assert await driver.command("alarm", fire=True) is None
        await wait_state(connected=False)
        await driver.command("connect")
        await wait_state(connected=True, kept=True)
        await driver.command("disconnect")
        await driver.command("restartBrowser", withoutPopup=True)
        await wait_state(connected=True, kept=True)


async def test_later_installs_resume_keepalive_and_grants(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site) as (driver, root):
        await wait_state(connected=True, kept=True)
        await driver.command("grant")
        assets = root / "updated"
        shutil.copytree(staging.EXTENSION_ASSETS, assets)
        manifest = assets / "manifest.json"
        contents = json.loads(manifest.read_bytes())
        manifest.write_text(json.dumps(contents | {"description": "Fixture update"}))
        await stage_variant(assets)
        expected = (staging.stage_path(paths()) / "build").read_text()
        state = await wait_state(worker_build=expected, manifest_build=expected, kept=True)
        assert state["origins"] == [signed_in_site]
        assert (await cli_read(signed_in_site + "/frames", connected=True)).ok
