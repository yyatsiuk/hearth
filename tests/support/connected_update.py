"""Exercise live install, a held navigation, a rejected build and offline Chrome startup."""

import asyncio
import json
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

import psutil

from hearth.config.daemon_paths import paths
from hearth.connected_browser import install as staging
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running, probe_health, stop_daemon
from hearth.models import ScrapeOptions
from hearth.tools.requests import ScrapeRequest

if TYPE_CHECKING:
    from tests.browser.test_connected_read import Driver, Handler


async def stop_fixture_daemon() -> None:
    """Shutdown acknowledges socket and browser closure before the Python process exits."""
    health = await probe_health()
    if health:
        process = psutil.Process(health.pid)
        await stop_daemon(expected_pid=health.pid)
        await asyncio.to_thread(process.wait, timeout=10)


async def stage_variant(assets: Path) -> None:
    """Run the real CLI against a fixture copy of the extension with an added API."""
    program = """
import sys
from pathlib import Path

import hearth.connected_browser.install as staging
from hearth.connected_browser.cli import app
staging.EXTENSION_ASSETS = Path(sys.argv.pop())
app()
"""
    cli = await asyncio.create_subprocess_exec(
        sys.executable, "-c", program, "install", str(assets), stdout=asyncio.subprocess.PIPE
    )
    stdout, _ = await asyncio.wait_for(cli.communicate(), 15)
    assert cli.returncode == 0 and b"Staged" in stdout


async def exercise(
    driver: "Driver",
    extension: Path,
    origin: str,
    handler: "type[Handler]",
    wait_connected: Callable[[bool], Awaitable[None]],
) -> None:
    clock = time.monotonic

    def elapsed(event: str) -> None:
        print(f"extension fixture +{clock() - start:.3f}s {event}", flush=True)

    root = paths().home.parent
    config = paths().home / "config.toml"
    assets = root / "variant"
    shutil.copytree(staging.EXTENSION_ASSETS, assets)
    manifest = assets / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["permissions"].append("idle")
    manifest.write_text(json.dumps(data), encoding="utf-8")
    await driver.command("grant")
    assert not (await driver.command("state"))["connectOnStartup"]
    await driver.command("connect")
    await wait_connected(True)
    before = await driver.command("worker")
    assert before["idleAPI"] == "undefined"
    async with ServiceClient() as client:
        request = ScrapeRequest(
            cwd=str(root),
            url=origin + "/update-hold",
            browser="connected",
            options=ScrapeOptions(timeout_s=50),
        )
        read = asyncio.create_task(client.scrape(request))
        try:
            assert await asyncio.to_thread(handler.holding.wait, 5)
            start = clock()
            await stage_variant(assets)
            elapsed("install finished while the fixture held the response headers")
            expected = (extension.parent / "build").read_text(encoding="utf-8")
            assert expected != before["manifest"]
            await asyncio.sleep(16)  # Outlast a daemon command poll with the read in flight.
            assert not read.done() and (await driver.command("worker"))["epoch"] == before["epoch"]
            assert not (extension.parent / "reload-requested").exists()
            elapsed("old worker still serving the original read; releasing headers")
        finally:
            handler.release.set()
        result = await read
        assert result.ok and "Session-only sentence" in result.markdown
        elapsed("original read returned its expected passage")
        async with asyncio.timeout(24):
            while True:
                state = await client.request("GET", "/v1/browser/status")
                if state["worker_build"] == expected and state["manifest_build"] == expected:
                    break
                await asyncio.sleep(0.1)
        elapsed("new manifest and native connection observed")
        worker = await driver.command("worker")
        assert worker["script"] == before["script"] == "/background.js"
        assert worker["epoch"] != before["epoch"] and worker["idleAPI"] == "function"
        snapshot = await driver.command("build")
        assert snapshot["state"]["runningBuild"] == expected
        assert not snapshot["state"]["connectOnStartup"]
        assert state["origins"] == [origin] and not state["busy"]
        assert handler.hits.count("/update-hold") == 1
        after = await client.scrape(request.model_copy(update={"url": origin + "/frames"}))
        assert after.ok and "Session-only sentence" in after.markdown
        elapsed("post-update read returned its expected passage")

        # Stage a genuine second build, but leave Chrome loading the previous worker.
        # This reproduces a mismatching reload without disabling the extension itself.
        await driver.command("openPopup")
        await driver.command("startupPreference", enabled=True)
        source = assets / "background.js"
        original = source.read_bytes()
        source.write_bytes((extension / "background.js").read_bytes())
        await stage_variant(assets)
        mismatch = (extension.parent / "build").read_text(encoding="utf-8")
        deadline = (await client.request("GET", "/v1/browser/status"))["idle_expires_at"]
        async with asyncio.timeout(35):
            while True:
                state = await client.request("GET", "/v1/browser/status")
                if state["worker_build"] == expected and state["manifest_build"] == mismatch:
                    break
                await asyncio.sleep(0.1)
        epoch = (await driver.command("worker"))["epoch"]
        status_cli = await asyncio.create_subprocess_exec(
            str(Path(sys.executable).with_name("hearth")),
            "browser",
            "status",
            stdout=asyncio.subprocess.PIPE,
        )
        output, _ = await asyncio.wait_for(status_cli.communicate(), 10)
        assert status_cli.returncode == 0 and b"not confirmed" in output
        assert state["idle_expires_at"] == deadline
        snapshot = await driver.command("build", notice="not confirmed")
        assert "not confirmed" in snapshot["notice"]
        assert snapshot["state"]["runningBuild"] == expected
        assert snapshot["state"]["connectOnStartup"]
        await asyncio.sleep(16)
        assert (await driver.command("worker"))["epoch"] == epoch
        retained = await client.scrape(request.model_copy(update={"url": origin + "/frames"}))
        assert retained.ok and "Session-only sentence" in retained.markdown
        elapsed(
            "same worker after another poll; reads work and popup and status report the mismatch"
        )
        await driver.command("openPopup")
        await driver.command("startupPreference", enabled=False)
        source.write_bytes(original)
        await stage_variant(assets)

    await driver.command("restartBrowser", withoutPopup=True)
    async with asyncio.timeout(8):
        while True:
            worker = await driver.command("worker")
            if worker and worker["startup"] == {"activated": True}:
                break
            await asyncio.sleep(0.05)
    await wait_connected(False)
    elapsed("Chrome restart with neither opt-in stayed disconnected")
    await stop_daemon()
    config.write_text("[connected_startup]\nenabled = true\n", encoding="utf-8")
    await driver.command("restartBrowser", withoutPopup=True)
    async with asyncio.timeout(8):
        while True:
            worker = await driver.command("worker")
            if worker and worker["startup"].get("startupAttempts") == 1:
                break
            await asyncio.sleep(0.05)
    await asyncio.sleep(1)  # Give the native host time to observe the absent daemon.
    assert not paths().socket.exists()
    start = clock()
    await ensure_running()
    await wait_connected(True)
    elapsed("config-only startup connected after first Hearth use, before opening any popup")
    await driver.command("openPopup")
    assert not (await driver.command("state"))["connectOnStartup"]
    await driver.command("disconnect")
    await wait_connected(False)
    await driver.command("reloadCard")
    await wait_connected(True)
    elapsed("config-only card reload connected again")

    # Abrupt worker termination can skip its port-disconnect callback altogether.
    config.write_text(
        "[connected_startup]\nenabled = true\n[connected_keepalive]\nenabled = true\n",
        encoding="utf-8",
    )
    await driver.command("openPopup")
    async with asyncio.timeout(20):
        while True:
            if (await driver.command("state")).get("kept"):
                break
            await asyncio.sleep(0.1)
    prior = await driver.command("worker")
    await driver.command("restart", waitForAlarm=True)
    async with ServiceClient() as client, asyncio.timeout(25):
        while True:
            state = await client.request("GET", "/v1/browser/status")
            worker = await driver.command("worker")
            if state["kept"] and worker and worker["epoch"] != prior["epoch"]:
                break
            await asyncio.sleep(0.1)
        assert (await client.scrape(request.model_copy(update={"url": origin + "/frames"}))).ok
    elapsed("alarm woke a terminated worker and restored a fixture read without a popup message")


def legacy_package(directory: Path) -> Path:
    """A 1.0.0 unpacked registration with a real reader but no build reporting."""
    source = directory / "legacy"
    shutil.copytree(staging.EXTENSION_ASSETS, source)
    manifest = source / "manifest.json"
    data = json.loads(manifest.read_bytes())
    current_worker = source / data["background"]["service_worker"]
    worker = current_worker.rename(source / "worker.js")
    worker.write_bytes(worker.read_bytes().replace(b"HEARTH_STAGED_BUILD", b"legacy"))
    data["background"]["service_worker"] = worker.name
    data["version"] = "1.0.0"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    return source
