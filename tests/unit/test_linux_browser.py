"""The browser hearth uses on Linux, its private screen, and what is said without one."""

import asyncio
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error

from hearth.config import BrowserSettings, Settings
from hearth.engine import router
from hearth.engine.browser import chrome, driver
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.detect import verdict
from hearth.engine.ladder import outcomes
from hearth.engine.router import Engine
from hearth.setup import agents, doctor
from hearth.system import desktop
from hearth.unlock import plain_window, session
from tests.support.engine_defaults import NullCache
from tests.support.platform import posix_only

pytestmark = posix_only

# As Playwright 1.65 printed it on Ubuntu 24.04 for its own Chromium, shortened (2026-12-16).
NO_SANDBOX = """BrowserType.launch: Target page, context or browser has been closed
Browser logs:

Chromium sandboxing failed!
================================
To avoid the sandboxing issue, do either of the following:"""


@pytest.fixture(autouse=True)
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")


def _manager(launch: AsyncMock, settings: BrowserSettings | None = None) -> ChromeManager:
    manager = ChromeManager(settings)
    manager._playwright = SimpleNamespace(  # type: ignore[assignment]
        chromium=SimpleNamespace(launch=launch, executable_path="/no/such/chromium")
    )
    return manager


def _install(root: Path, place: str) -> Path:
    program = root / place
    program.parent.mkdir(parents=True)
    program.write_text("fixture", encoding="utf-8")
    program.chmod(0o755)
    return program


def test_an_installed_browser_comes_before_playwrights_own(tmp_path: Path) -> None:
    bundled = _install(tmp_path, "home/.cache/ms-playwright/chrome")

    def find() -> Path | None:
        return chrome.discover_chrome(None, bundled, platform="linux", root=tmp_path)

    _install(tmp_path, "usr/bin/chromium-browser")  # Ubuntu's script that starts the snap
    assert find() == bundled
    fedora = _install(tmp_path, "usr/lib64/chromium-browser/chromium-browser")
    assert find() == fedora
    debian = _install(tmp_path, "usr/lib/chromium/chromium")
    assert find() == debian
    google = _install(tmp_path, "opt/google/chrome/chrome")
    assert find() == google


async def test_chrome_draws_on_a_private_screen_and_never_on_the_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch, display = AsyncMock(), Mock(environment={"DISPLAY": ":73", "XAUTHORITY": "/key"})
    manager = _manager(launch)
    monkeypatch.setattr(driver, "runs_hidden", lambda _settings: True)
    monkeypatch.setattr(driver, "open_display", AsyncMock(return_value=display))
    monkeypatch.setattr(driver, "discover_chrome", lambda *_: Path("/opt/google/chrome/chrome"))
    monkeypatch.setattr(driver, "paths", lambda: SimpleNamespace(chrome_profiles=tmp_path))
    monkeypatch.setattr(manager, "_profile_process", AsyncMock(return_value=Mock(pid=12345)))
    await manager._launch()
    options = launch.call_args.kwargs
    assert options["headless"] is False and options["env"] == display.environment
    # Chrome finds a Wayland desktop by itself and would open its window there.
    assert "--ozone-platform=x11" in options["args"]
    # Without it Chrome asks the person to unlock their keyring.
    assert "--password-store=basic" in options["args"]
    assert "--no-sandbox" not in options["args"]
    monkeypatch.setattr(manager, "_terminate_owned", AsyncMock(return_value=True))
    launch.return_value.is_connected = lambda: False
    await manager._close_browser()
    display.stop.assert_called_once_with()


async def test_chrome_runs_headless_when_the_screen_does_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = AsyncMock()
    manager = _manager(launch)
    failure = AsyncMock(side_effect=OSError("Xvfb did not start: no sockets"))
    monkeypatch.setattr(driver, "runs_hidden", lambda _settings: True)
    monkeypatch.setattr(driver, "open_display", failure)
    await manager._launch()
    assert launch.call_args.kwargs["headless"] is True and not manager.windowed
    assert manager.screen_problem == "Xvfb did not start: no sockets"


async def test_a_refused_sandbox_is_not_reported_as_a_closed_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _manager(AsyncMock(side_effect=Error(NO_SANDBOX)), BrowserSettings(mode="headless"))
    monkeypatch.setattr(manager, "_stop_playwright", AsyncMock())
    with pytest.raises(RuntimeError) as failed:
        await manager._launch()
    document = outcomes.error("https://example.org", str(failed.value))
    assert document.block and document.block.kind == "browser_sandbox"
    assert "install Google Chrome" in document.block.suggestion


BROKEN_DRIVER = Exception("Connection closed while reading from the driver")


async def test_doctor_reports_a_broken_driver_on_a_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    playwright = AsyncMock()
    playwright.__aenter__.side_effect = BROKEN_DRIVER
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: playwright)
    check = await doctor._chrome_check(Settings(browser=BrowserSettings(mode="headless")))
    assert not check.passed and "driver" in check.detail and "apt" not in check.detail
    assert "apt" not in verdict.driver_failed_step("darwin")


async def test_a_driver_without_its_library_names_the_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(driver, "reap_orphans", AsyncMock())
    monkeypatch.setattr(
        driver, "async_playwright", lambda: Mock(start=AsyncMock(side_effect=BROKEN_DRIVER))
    )
    with pytest.raises(RuntimeError) as failed:
        await ChromeManager()._launch()
    document = outcomes.error("https://example.org", str(failed.value))
    assert document.block and document.block.kind == "browser_driver"
    assert "libatomic1" in verdict.driver_failed_step("linux")


@pytest.mark.parametrize("sandbox", [True, False])
async def test_the_sandbox_is_off_only_when_the_person_says_so(
    sandbox: bool, tmp_path: Path
) -> None:
    launch, settings = AsyncMock(), BrowserSettings(mode="headless", sandbox=sandbox)
    await _manager(launch, settings)._launch()
    assert launch.call_args.kwargs["chromium_sandbox"] is sandbox
    arguments = driver.hidden_launch_args(tmp_path, settings)
    assert ("--no-sandbox" in arguments) is not sandbox


async def test_a_stored_pass_counts_without_a_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    # A daemon started over SSH or before the login cannot open the window itself. The pass that
    # `hearth unlock` stores from a terminal on the desktop still fits its Chrome.
    monkeypatch.setattr(router, "runs_hidden", lambda _settings: True)
    monkeypatch.setattr(desktop, "session_environment", lambda: None)
    async with Engine(cache=NullCache()) as engine:
        assert not engine.unlock_available
        assert engine.browser_reader._passes_fit


@pytest.mark.parametrize("sandbox", [True, False])
async def test_the_unlock_window_follows_the_sandbox_setting(
    sandbox: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = Mock(returncode=0)
    start = AsyncMock(return_value=process)
    reopen = AsyncMock()
    reopen.return_value.cookies.return_value = []
    playwright = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=reopen))
    monkeypatch.setattr(plain_window, "chrome_binary", lambda _settings: Path("/chrome"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(plain_window, "async_playwright", lambda: nullcontext(playwright))
    settings = BrowserSettings(sandbox=sandbox)
    async with plain_window.plain_window("https://example.org", settings) as window:
        await window.cookies()
    assert ("--no-sandbox" in start.call_args.args) is not sandbox
    # Playwright's own default for this call is off.
    assert reopen.call_args.kwargs["chromium_sandbox"] is sandbox


def test_unlock_says_what_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings()
    monkeypatch.setattr(session, "runs_hidden", lambda _settings: False)
    assert "apt install xvfb" in str(session.display_problem(settings))
    monkeypatch.setattr(session, "runs_hidden", lambda _settings: True)
    monkeypatch.setattr(desktop, "session_environment", lambda: None)
    assert "No display" in str(session.display_problem(settings))
    monkeypatch.setattr(desktop, "session_environment", lambda: {"DISPLAY": ":0"})
    assert session.display_problem(settings) is None


def test_claude_desktop_is_found_in_the_config_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    (found,) = agents._claude_desktop(tmp_path)
    assert found.path == tmp_path / ".config/Claude/claude_desktop_config.json"
    assert not found.detected
    found.path.parent.mkdir(parents=True)
    assert found.detected
