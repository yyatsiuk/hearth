"""Chrome selection is shared by diagnostics and launch."""

import plistlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright import async_api

from hearth.config import BrowserSettings, Settings
from hearth.engine.browser.chrome import discover_chrome
from hearth.setup import doctor
from tests.support.platform import needs_symlinks


def make_app(path: Path, name: str = "Google Chrome") -> Path:
    executable = path / "Contents" / "MacOS" / name
    executable.parent.mkdir(parents=True)
    executable.write_text("fixture", encoding="utf-8")
    executable.chmod(0o755)
    return path


def test_mac_prefers_installed_chrome_and_finds_user_install(tmp_path: Path) -> None:
    system = make_app(tmp_path / "system" / "Google Chrome.app")
    user = make_app(tmp_path / "home" / "Applications" / "Google Chrome.app")
    bundled = make_app(tmp_path / "Chromium.app", "Chromium") / "Contents/MacOS/Chromium"
    kwargs = {"platform": "darwin", "home": tmp_path / "home", "system_app": system}
    assert discover_chrome(None, bundled, **kwargs) == system
    system.rename(system.with_suffix(".disabled"))
    assert discover_chrome(None, bundled, **kwargs) == user
    user.rename(user.with_suffix(".disabled"))
    assert discover_chrome(None, bundled, **kwargs) == bundled.parents[2]


def test_override_is_authoritative_and_invalid_path_is_reported(tmp_path: Path) -> None:
    custom = make_app(tmp_path / "Custom.app")
    assert discover_chrome(custom, None, platform="darwin") == custom
    executable = custom / "Contents/MacOS/Google Chrome"
    assert discover_chrome(executable, None, platform="darwin") == custom
    with pytest.raises(ValueError, match="Chrome override"):
        discover_chrome(tmp_path / "missing.app", None, platform="darwin")


def test_headless_uses_installed_playwright_binary(tmp_path: Path) -> None:
    executable = tmp_path / "chrome"
    executable.write_text("fixture", encoding="utf-8")
    executable.chmod(0o755)
    assert discover_chrome(None, executable, platform="linux") == executable
    executable.unlink()
    assert discover_chrome(None, executable, platform="linux") is None


@pytest.mark.parametrize(
    ("message", "kind", "remedy"),
    [
        (
            "Chrome not found; install Google Chrome or Playwright Chromium",
            "browser_missing",
            "Install",
        ),
        (
            "Chrome override /missing is not a usable app or executable",
            "browser_config",
            "browser.chrome_app",
        ),
        (
            "BrowserType.launch: Executable doesn't exist at /fixture",
            "chromium_missing",
            "Playwright Chromium",
        ),
        ("Connection closed", "network", "Check the URL"),
    ],
)
def test_browser_install_errors_have_their_own_next_step(
    message: str, kind: str, remedy: str
) -> None:
    from hearth.engine.ladder import outcomes  # noqa: PLC0415

    doc = outcomes.error("https://example.org", message)
    assert doc.block and doc.block.kind == kind and remedy in doc.block.suggestion


@pytest.mark.parametrize("name", ["Google Chrome for Testing", "Google Chrome Beta"])
def test_bundle_uses_declared_executable(tmp_path: Path, name: str) -> None:
    app = make_app(tmp_path / "Chrome.app", name)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": name}))
    executable = app / "Contents" / "MacOS" / name
    assert discover_chrome(app, None, platform="darwin") == app
    assert discover_chrome(executable, None, platform="darwin") == app


def test_bundle_rejects_plist_path_traversal(tmp_path: Path) -> None:
    app = make_app(tmp_path / "Chrome.app", "inside")
    outside = app / "Contents" / "outside"
    outside.write_text("fixture", encoding="utf-8")
    outside.chmod(0o755)
    (app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleExecutable": "../outside"})
    )
    with pytest.raises(ValueError, match="Chrome override"):
        discover_chrome(app, None, platform="darwin")


@needs_symlinks
def test_bundle_rejects_executable_symlink_outside_bundle(tmp_path: Path) -> None:
    app = tmp_path / "Chrome.app"
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.write_text("fixture", encoding="utf-8")
    outside.chmod(0o755)
    (macos / "Google Chrome").symlink_to(outside)
    with pytest.raises(ValueError, match="Chrome override"):
        discover_chrome(app, None, platform="darwin")


async def test_headless_doctor_checks_actual_launch_when_full_chromium_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = SimpleNamespace(close=AsyncMock())
    chromium = SimpleNamespace(
        executable_path=str(tmp_path / "missing"), launch=AsyncMock(return_value=browser)
    )

    class PlaywrightContext:
        async def __aenter__(self):
            return SimpleNamespace(chromium=chromium)

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(async_api, "async_playwright", PlaywrightContext)
    check = await doctor._chrome_check(Settings(browser=BrowserSettings(mode="headless")))
    assert check.passed
    chromium.launch.assert_awaited_once()
    browser.close.assert_awaited_once()


async def test_linux_driver_missing_shared_library_gives_install_remedy(monkeypatch) -> None:
    class BrokenDriver:
        async def __aenter__(self):
            raise Exception("Connection closed while reading from the driver")

        async def __aexit__(self, *_args):
            pass

    settings = Settings()  # read the way this system reads files
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    monkeypatch.setattr(async_api, "async_playwright", BrokenDriver)
    check = await doctor._chrome_check(settings)
    assert not check.passed
    assert "libatomic1" in check.detail and "install --with-deps chromium" in check.detail


def _install(folder: Path, *parts: str) -> Path:
    executable = folder.joinpath(*parts)
    executable.parent.mkdir(parents=True)
    executable.write_text("fixture", encoding="utf-8")
    executable.chmod(0o755)
    return executable


def _windows(tmp_path: Path) -> dict[str, str]:
    return {
        "LOCALAPPDATA": str(tmp_path / "local"),
        "PROGRAMFILES": str(tmp_path / "files"),
        "PROGRAMFILES(X86)": str(tmp_path / "files86"),
    }


def test_windows_prefers_every_chrome_place_over_any_edge_place(tmp_path: Path) -> None:
    bundled = _install(tmp_path, "bundled", "chrome.exe")
    environment = _windows(tmp_path)
    edge = _install(tmp_path, "local", "Microsoft", "Edge", "Application", "msedge.exe")
    kwargs = {"platform": "win32", "environment": environment}
    assert discover_chrome(None, bundled, **kwargs) == edge
    chrome86 = _install(tmp_path, "files86", "Google", "Chrome", "Application", "chrome.exe")
    assert discover_chrome(None, bundled, **kwargs) == chrome86
    chrome64 = _install(tmp_path, "files", "Google", "Chrome", "Application", "chrome.exe")
    assert discover_chrome(None, bundled, **kwargs) == chrome64
    chrome_user = _install(tmp_path, "local", "Google", "Chrome", "Application", "chrome.exe")
    assert discover_chrome(None, bundled, **kwargs) == chrome_user


@pytest.mark.parametrize("folder", ["Program Files", "Program Files (x86)"])
def test_windows_finds_chrome_for_an_agent_that_passes_few_variables_on(
    tmp_path: Path, folder: str
) -> None:
    # The variables of mcp.client.stdio on Windows; PROGRAMFILES is not among them.
    environment = {
        "HOMEDRIVE": str(tmp_path / "network drive"),  # a company can put the home elsewhere
        "SYSTEMDRIVE": str(tmp_path),
        "LOCALAPPDATA": str(tmp_path / "local"),
    }
    chrome = _install(tmp_path, folder, "Google", "Chrome", "Application", "chrome.exe")
    assert discover_chrome(None, None, platform="win32", environment=environment) == chrome


def test_windows_falls_back_to_playwright_chromium_then_nothing(tmp_path: Path) -> None:
    bundled = _install(tmp_path, "bundled", "chrome.exe")
    kwargs = {"platform": "win32", "environment": _windows(tmp_path)}
    assert discover_chrome(None, bundled, **kwargs) == bundled
    assert discover_chrome(None, None, **kwargs) is None
    assert discover_chrome(None, None, platform="win32", environment={}) is None


def test_windows_override_stays_authoritative(tmp_path: Path) -> None:
    _install(tmp_path, "files", "Google", "Chrome", "Application", "chrome.exe")
    custom = _install(tmp_path, "custom", "browser.exe")
    kwargs = {"platform": "win32", "environment": _windows(tmp_path)}
    assert discover_chrome(custom, None, **kwargs) == custom
    with pytest.raises(ValueError, match="Chrome override"):
        discover_chrome(tmp_path / "missing.exe", None, **kwargs)


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_missing_browser_advice_is_true_for_the_system(platform: str) -> None:
    from hearth.engine.detect.verdict import browser_missing_step  # noqa: PLC0415

    advice = browser_missing_step(platform)
    assert ("/Applications" in advice) == (platform == "darwin")
    assert ("Edge" in advice) == (platform == "win32")
    assert ("browser.chrome_app" in advice) == (platform == "linux")
