"""Chrome's real startup, native-port loss, idle expiry and a user-requested disconnect."""

import asyncio
import json
import os
import shlex
import shutil
import subprocess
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
from tests.support.platform import need_fixture_chrome, needs_connected_browser

from hearth.config.daemon_paths import paths
from hearth.connected_browser import install as staging
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running, probe_health, stop_daemon

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]


def configure(enabled: bool, *, startup: bool = True) -> None:
    def flag(value: bool) -> str:
        return str(value).lower()

    (paths().home / "config.toml").write_text(
        f"[connected_keepalive]\nenabled = {flag(enabled)}\n"
        f"[connected_startup]\nenabled = {flag(startup)}\n"
        "[connected_session]\nidle_minutes = 1\n",
        encoding="utf-8",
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
    any_site: bool = False,
) -> AsyncIterator[tuple[Driver, Path]]:
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hck-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        patch.setenv("HEARTH_HOME", str(root / "home"))
        paths().home.mkdir(mode=0o700)
        chrome = root / f"chrome-{root.name}"
        chrome.mkdir(mode=0o700)
        configure(enabled, startup=startup)
        if any_site:
            with (paths().home / "config.toml").open("a", encoding="utf-8") as config:
                config.write(
                    '[connected_any_site]\nenabled = true\nallow_protected = ["127.0.0.1"]\n'
                )
        extension = staging.install(paths(), chrome)
        if count_starts:
            # Record each real native launch and exec it with the same PID in this fixture.
            launcher = extension.parent / "native-host"
            original = launcher.read_text(encoding="utf-8")
            launcher.write_text(
                original.replace(
                    "#!/bin/sh\n",
                    "#!/bin/sh\n" + 'echo "$$" >> ' + shlex.quote(str(root / "starts")) + "\n",
                ),
                encoding="utf-8",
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
        starts = (root / "starts").read_text(encoding="utf-8")
        await asyncio.sleep(76)  # One full idle minute plus a daemon long poll.
        assert (root / "starts").read_text(encoding="utf-8") == starts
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
        starts = root / "starts"
        await _kept_host(driver, starts)
        before = len(starts.read_text(encoding="utf-8").splitlines())
        await stop_daemon()
        started = time.monotonic()
        async with asyncio.timeout(8):
            while len(starts.read_text(encoding="utf-8").splitlines()) == before:  # noqa: ASYNC110 - external process
                await asyncio.sleep(0.05)
        delay = await driver.command("alarm")
        assert 165 <= delay <= 180
        await driver.command("alarm", fire=True)  # Wake during the socket wait.
        await asyncio.sleep(4)
        added = len(starts.read_text(encoding="utf-8").splitlines()) - before
        print(f"Offline {time.monotonic() - started:.1f}s, {added} host start(s), alarm {delay}s.")
        assert added == 1 and not paths().socket.exists()
        await ensure_running()
        ready = time.monotonic()
        state = await wait_state(connected=True, kept=True)
        print(f"Graceful restart: connected {time.monotonic() - ready:.2f}s after daemon ready.")
        assert state["origins"] == [signed_in_site]
        assert (await cli_read(signed_in_site + "/frames", connected=True)).ok


def _reaches(proc: psutil.Process, socket: Path) -> bool:
    """Whether the process holds a connection to the daemon's socket."""
    # The kernel reports the bound address even when the launcher used a symlink.
    if sys.platform != "linux":
        return any(c.raddr and socket.samefile(str(c.raddr)) for c in proc.net_connections("unix"))
    # Linux names the daemon's end alone; the other end is known by its number.
    command = ["ss", "-xpnH", "state", "connected"]
    listing = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", check=True, timeout=10
    )
    rows = [line.split() for line in listing.stdout.splitlines()]
    sockets = [row[-5:] if row[-1].startswith("users:") else row[-4:] for row in rows]
    peers = {own[3] for own in sockets if own[0] == str(socket.resolve())}
    return any(own[1] in peers and f"pid={proc.pid}," in own[-1] for own in sockets)


def _native_host(pid: int, socket: Path, *, connected: bool = False) -> psutil.Process | None:
    socket_name = str(socket)
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return None
        native = ["-m", "hearth.connected_browser.native", "--socket", socket_name]
        args = proc.cmdline()  # The store copy's ID may follow the socket.
        if not any(args[start : start + 4] == native for start in range(len(args))):
            return None
        # The startup probe uses the same command line but never connects to the daemon.
        if connected and not _reaches(proc, socket):
            return None
        return proc
    except (psutil.NoSuchProcess, FileNotFoundError):
        return None  # The host or its socket can disappear during the lookup.


async def _kept_host(driver: Driver, starts: Path, *, after: int = 0) -> psutil.Process:
    socket = paths().socket

    def connected_host() -> psutil.Process | None:
        for line in reversed(starts.read_text(encoding="utf-8").splitlines()[after:]):
            if host := _native_host(int(line), socket, connected=True):
                return host
        return None

    async with asyncio.timeout(20):
        while True:
            kept = (await driver.command("state")).get("kept")
            if kept and (host := await asyncio.to_thread(connected_host)):
                return host
            await asyncio.sleep(0.1)


async def test_reconnect_when_restart_leaves_a_stale_socket(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site, count_starts=True, any_site=True) as (
        driver,
        root,
    ):
        await wait_state(connected=True, kept=True, any_site_active=True)
        starts = root / "starts"
        await _kept_host(driver, starts)
        before = len(starts.read_text(encoding="utf-8").splitlines())
        health = await probe_health()
        assert health
        daemon = psutil.Process(health.pid)
        assert str(paths().home) in daemon.cmdline()
        daemon.kill()
        await asyncio.to_thread(daemon.wait, timeout=5)
        assert paths().socket.is_socket() and await probe_health() is None
        async with asyncio.timeout(8):
            while len(starts.read_text(encoding="utf-8").splitlines()) == before:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        # Leave the stale socket present while the replacement host tries to connect.
        await asyncio.sleep(2)
        launched = starts.read_text(encoding="utf-8").splitlines()[before:]
        assert len(launched) == 1
        waiting = _native_host(int(launched[0]), paths().socket)
        print(
            f"Stale socket, native launches: {len(launched)}, alive: {waiting is not None}",
            flush=True,
        )
        assert waiting is not None
        assert (await ensure_running()).pid != health.pid
        ready = time.monotonic()
        async with asyncio.timeout(12):
            await wait_state(connected=True, kept=True, any_site_active=True)
        gap = time.monotonic() - ready
        print(f"Any-site connected {gap:.2f}s after daemon ready.", flush=True)
        assert gap < 10
        assert starts.read_text(encoding="utf-8").splitlines()[before:] == launched
        assert (await cli_read(signed_in_site + "/frames", connected=True)).ok


async def test_reconnect_after_native_host_kill_with_profile_checkbox_only(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with profile(monkeypatch, signed_in_site, startup=False, count_starts=True) as (
        driver,
        root,
    ):
        # A fresh daemon already reports disconnected while Chrome's startup probe is in flight.
        await driver.command("waitForStartupCheck")
        await wait_state(connected=False)
        await driver.command("startupPreference", enabled=True)
        await wait_state(connected=True, kept=True)
        starts = root / "starts"
        await _kept_host(driver, starts)
        await driver.command("grant")
        proc = await _kept_host(driver, starts)
        before = len(starts.read_text(encoding="utf-8").splitlines())
        proc.kill()
        async with asyncio.timeout(12):
            replacement = await _kept_host(driver, starts, after=before)
        assert replacement != proc
        page = await cli_read(signed_in_site + "/frames", connected=True)
        assert page.ok and "Session-only sentence" in page.markdown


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
        manifest.write_text(
            json.dumps(contents | {"description": "Fixture update"}), encoding="utf-8"
        )
        await stage_variant(assets)
        expected = (staging.stage_path(paths()) / "build").read_text(encoding="utf-8")
        state = await wait_state(worker_build=expected, manifest_build=expected, kept=True)
        assert state["origins"] == [signed_in_site]
        assert (await cli_read(signed_in_site + "/frames", connected=True)).ok
