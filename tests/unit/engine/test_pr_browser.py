import asyncio
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psutil
import pytest
from playwright.async_api import Error

from hearth.config import BrowserSettings, SettleSettings
from hearth.engine.browser import driver as browser
from hearth.engine.browser.cdp_targets import TargetGuard
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.settle import _quiesce
from hearth.engine.snapshot import frames as snapshot_frames
from hearth.engine.snapshot.page import Node, Rect
from hearth.system.spawn import python_environment, python_executable
from tests.support.platform import hidden_window, needs_symlinks


async def test_iframe_tree_attachment_runs_off_event_loop(monkeypatch) -> None:
    class Frame:
        def __init__(self, parent=None):
            self.parent_frame = parent
            self.url = "https://fixture.invalid/frame"

    main = Frame()
    child = Frame(main)
    session = SimpleNamespace(send=AsyncMock(return_value={"backendNodeId": 1}))
    child_session = SimpleNamespace(
        send=AsyncMock(return_value={"frameTree": {"frame": {"id": "child"}}}),
        detach=AsyncMock(),
    )
    page = SimpleNamespace(
        main_frame=main,
        frames=[main, child],
        context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=child_session)),
    )
    root = Node(tag="iframe", backend_node_id=1, rect=Rect(0, 0, 600, 200))
    read = AsyncMock(return_value=Node(tag="#text", text="Frame prose"))
    loop_thread = threading.get_ident()
    original = snapshot_frames._attach

    def attach(node, frames):
        assert threading.get_ident() != loop_thread
        return original(node, frames)

    monkeypatch.setattr(snapshot_frames, "_attach", attach)
    result = await snapshot_frames.attach_frames(page, session, root, read)
    assert result.children[0].text == "Frame prose"


async def test_headless_launch_requests_sandbox_and_omits_pointer_emulation() -> None:
    launch = AsyncMock()
    manager = ChromeManager(BrowserSettings(mode="headless"), proxied=True)
    manager._playwright = SimpleNamespace(
        chromium=SimpleNamespace(launch=launch, executable_path="/bundled/chromium")
    )
    await manager._launch()
    options = launch.call_args.kwargs
    assert options.get("chromium_sandbox") is True
    assert "--disable-quic" in options["args"]
    assert "--disable-http2" not in options["args"]
    assert (
        "--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4"
        in options.get("ignore_default_args", [])
    )


async def test_bare_hidden_executable_uses_a_private_devtools_pipe(tmp_path, monkeypatch) -> None:
    launch = AsyncMock()
    manager = ChromeManager(BrowserSettings(mode="hidden"), proxied=True)
    manager._playwright = SimpleNamespace(
        chromium=SimpleNamespace(launch=launch, executable_path="/bundled/chromium")
    )
    monkeypatch.setattr(browser, "discover_chrome", lambda *_args: tmp_path / "chromium")
    monkeypatch.setattr(browser, "paths", lambda: SimpleNamespace(chrome_profiles=tmp_path))
    monkeypatch.setattr(manager, "_profile_process", AsyncMock(return_value=Mock(pid=12345)))

    async def no_tcp_launch(*args, **kwargs):
        debugging = [arg for arg in args if "debugging" in str(arg)]
        pytest.fail(f"Chrome launched outside Playwright with {debugging}")

    monkeypatch.setattr(browser.asyncio, "create_subprocess_exec", no_tcp_launch)
    assert await manager._launch_hidden() is launch.return_value
    options = launch.call_args.kwargs
    assert options["executable_path"] == str(tmp_path / "chromium")
    assert options["headless"] is False and options["chromium_sandbox"] is True
    assert "--remote-debugging-pipe" in options["args"]
    assert "--disable-quic" in options["args"]
    assert "--disable-http2" not in options["args"]
    assert not any(arg.startswith("--remote-debugging-port") for arg in options["args"])
    assert "--enable-automation" in options["args"]
    assert f"--user-data-dir={manager._profile}" in options["args"]


async def test_complete_document_uses_shorter_sample_interval(monkeypatch) -> None:
    delays = []

    async def sleep(delay):
        delays.append(delay)

    page = SimpleNamespace(
        evaluate=AsyncMock(
            return_value={
                "length": 1000,
                "ready": "complete",
                "challenge": False,
            }
        )
    )
    monkeypatch.setattr("hearth.engine.browser.settle.asyncio.sleep", sleep)
    await _quiesce(page, SettleSettings(), time.monotonic() + 10)
    assert sum(delays) < 0.5


@pytest.mark.parametrize("loaded_at", [3, 20], ids=["hydrates", "bounded_wait"])
async def test_loading_marker_is_honored_after_short_placeholder_grace(
    monkeypatch, loaded_at: int
) -> None:
    clock = [0.0]
    observed_loaded = []

    async def evaluate(expression, mode):
        loaded = clock[0] >= loaded_at
        observed_loaded.append(loaded)
        return {
            "length": 1000 if loaded else 30,
            "ready": "complete",
            "challenge": False,
            "pending": not loaded,
        }

    async def sleep(delay):
        clock[0] += delay

    monkeypatch.setattr("hearth.engine.browser.settle.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("hearth.engine.browser.settle.asyncio.sleep", sleep)
    await _quiesce(SimpleNamespace(evaluate=evaluate), SettleSettings(), 10)
    if loaded_at == 3:
        assert any(observed_loaded)
        assert 3 <= clock[0] < 3.5
    else:
        assert not any(observed_loaded)
        assert 8 <= clock[0] < 8.2


async def test_unguardable_child_is_counted_and_only_debug_logged(caplog) -> None:
    parent = SimpleNamespace(send=AsyncMock(return_value={"success": True}))
    child = SimpleNamespace(
        on=lambda *args: None, send=AsyncMock(side_effect=Error("no Fetch")), parent=parent
    )
    guard = TargetGuard(lambda *args: None)
    with caplog.at_level(logging.DEBUG):
        await guard._start(child, "worker-target")
    assert not any(record.levelno >= logging.WARNING for record in caplog.records)
    assert guard.closed_child_targets == 1


async def test_disconnected_chrome_is_terminated_before_profile_removal(tmp_path) -> None:
    profile = tmp_path / "home with spaces" / "hearth-owned"
    profile.mkdir(parents=True)
    proc = await asyncio.create_subprocess_exec(
        python_executable(),
        "-c",
        "import time; time.sleep(60)",
        f"--user-data-dir={profile}",
        env={**os.environ, **python_environment()},
    )
    # Windows looks for the owned browser among programs with a browser's name.
    manager = ChromeManager(BrowserSettings(chrome_app=Path(python_executable())))
    manager._profile = profile
    manager._process = psutil.Process(proc.pid)
    manager._browser = SimpleNamespace(is_connected=lambda: False)
    try:
        await manager.close()
        await asyncio.sleep(0.05)
        assert proc.returncode is not None
        assert not profile.exists()
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


async def test_cleanup_refuses_a_different_process_with_the_same_pid(tmp_path, monkeypatch) -> None:
    manager = ChromeManager()
    manager._profile = tmp_path
    manager._process = Mock(spec=psutil.Process, pid=123)
    replacement = Mock(spec=psutil.Process, pid=123)
    monkeypatch.setattr(manager, "_profile_process", AsyncMock(return_value=replacement))
    assert not await manager._terminate_owned()
    replacement.terminate.assert_not_called()
    replacement.kill.assert_not_called()


def test_unreadable_argv_requires_confirmed_exit() -> None:
    process = Mock(spec=psutil.Process)
    process.cmdline.side_effect = psutil.AccessDenied(123)
    process.status.return_value = psutil.STATUS_ZOMBIE
    assert browser._process_profile(process) is None

    process.status.return_value = psutil.STATUS_RUNNING
    with pytest.raises(psutil.AccessDenied):
        browser._process_profile(process)


@needs_symlinks
async def test_orphan_reaper_resolves_profile_symlinks(tmp_path, monkeypatch) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    profile = actual / "hearth-orphan"
    profile.mkdir()
    (profile / "hearth-owner.json").write_text(json.dumps({"pid": 987654321}), encoding="utf-8")
    owned = Mock(pid=12345)
    owned.parent.return_value = None
    owned.ppid.return_value = 1
    owned.cmdline.return_value = ["chrome", f"--user-data-dir={alias / profile.name}"]
    monkeypatch.setattr(browser, "paths", lambda: SimpleNamespace(chrome_profiles=alias))
    monkeypatch.setattr(browser, "matching", lambda pattern, names: [owned])
    monkeypatch.setattr(browser, "orphaned", lambda process: True)
    monkeypatch.setattr(browser, "is_running", lambda pid: False)
    await browser.reap_orphans()
    owned.terminate.assert_called_once_with()


@hidden_window
@pytest.mark.parametrize("installed_app", [True, False], ids=["installed", "bundled"])
async def test_attach_failure_terminates_launched_chrome(
    tmp_path, monkeypatch, installed_app: bool
) -> None:
    launched = []
    original_spawn = asyncio.create_subprocess_exec
    installed_path = Path("/Applications/Google Chrome.app")
    bundled_path = tmp_path / "bundled" / "Chromium.app"

    async def spawn(*args, **kwargs):
        if args[0] != "/usr/bin/open":
            return await original_spawn(*args, **kwargs)
        assert args[args.index("-a") + 1] == str(installed_path if installed_app else bundled_path)
        assert [arg for arg in args if arg.startswith("--remote-debugging")] == [
            "--remote-debugging-port=0"
        ]
        profile = Path(
            next(arg.split("=", 1)[1] for arg in args if arg.startswith("--user-data-dir="))
        )
        proc = await original_spawn(
            sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={profile}"
        )
        launched.append(proc)
        (profile / "DevToolsActivePort").write_text(
            "12345\n/devtools/browser/fixture\n", encoding="utf-8"
        )
        return SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))

    chromium = SimpleNamespace(
        executable_path=str(bundled_path / "Contents" / "MacOS" / "Chromium"),
        connect_over_cdp=AsyncMock(side_effect=Error("attach timeout")),
    )
    manager = ChromeManager(BrowserSettings(mode="hidden"))
    manager._playwright = SimpleNamespace(chromium=chromium, stop=AsyncMock())
    monkeypatch.setattr(browser.sys, "platform", "darwin")
    monkeypatch.setattr(
        browser, "discover_chrome", lambda *_args: installed_path if installed_app else bundled_path
    )
    monkeypatch.setattr(browser, "paths", lambda: SimpleNamespace(chrome_profiles=tmp_path))
    monkeypatch.setattr(browser.asyncio, "create_subprocess_exec", spawn)
    try:
        with pytest.raises(Error, match="attach timeout"):
            async with manager.page():
                pass
        chromium.connect_over_cdp.assert_awaited_once_with(
            "ws://127.0.0.1:12345/devtools/browser/fixture", timeout=15000
        )
        await asyncio.sleep(0.05)
        assert launched[0].returncode is not None
        assert not list(tmp_path.glob("hearth-*"))
    finally:
        await manager.close()
        for proc in launched:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()


@hidden_window
async def test_cancel_during_mac_launch_stops_late_browser(tmp_path, monkeypatch) -> None:
    """LaunchServices can start Chrome after the request awaiting open has timed out."""
    manager = ChromeManager(BrowserSettings(mode="hidden"))
    chromium = SimpleNamespace(executable_path="/bundled/chromium", connect_over_cdp=AsyncMock())
    manager._playwright = SimpleNamespace(chromium=chromium, stop=AsyncMock())
    monkeypatch.setattr(manager, "_has_screen", AsyncMock(return_value=True))
    monkeypatch.setattr(browser, "discover_chrome", lambda *_: tmp_path / "Chrome.app")
    monkeypatch.setattr(browser, "paths", lambda: SimpleNamespace(chrome_profiles=tmp_path))
    original_spawn = asyncio.create_subprocess_exec
    opening, release = asyncio.Event(), asyncio.Event()

    async def late_browser(profile: Path) -> asyncio.subprocess.Process:
        await release.wait()
        proc = await original_spawn(
            sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={profile}"
        )
        if await asyncio.to_thread(profile.exists):
            (profile / "DevToolsActivePort").write_text(
                "12345\n/devtools/browser/fixture\n", encoding="utf-8"
            )
        return proc

    async def spawn(*args, **kwargs):
        assert args[0] == "/usr/bin/open"
        profile = Path(next(a.split("=", 1)[1] for a in args if a.startswith("--user-data-dir=")))
        nonlocal started
        started = asyncio.create_task(late_browser(profile))

        async def communicate():
            opening.set()
            await asyncio.shield(started)
            return b"", b""

        return SimpleNamespace(returncode=0, communicate=communicate)

    started: asyncio.Task[asyncio.subprocess.Process]
    monkeypatch.setattr(browser.asyncio, "create_subprocess_exec", spawn)
    launch = asyncio.create_task(manager._launch())
    await asyncio.wait_for(opening.wait(), timeout=5)
    launch.cancel()
    # Give premature cleanup the opportunity to discard the profile before Chrome appears.
    await asyncio.wait({launch}, timeout=0.2)
    release.set()
    proc = await started
    try:
        with pytest.raises(asyncio.CancelledError):
            await launch
        assert proc.returncode is not None
        assert not list(tmp_path.glob("hearth-*"))
        chromium.connect_over_cdp.assert_not_awaited()
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()
        await manager.close()
