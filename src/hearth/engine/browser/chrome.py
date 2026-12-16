"""Select the same usable Chrome for diagnostics and browser startup."""

import logging
import os
import plistlib
import sys
from collections.abc import Mapping
from pathlib import Path
from xml.parsers.expat import ExpatError

from hearth.system.programs import program_folders

log = logging.getLogger(__name__)

# Program names, in the form `system.processes.plain_name` gives, of the browsers hearth drives.
BROWSER_NAMES = frozenset(
    {
        "chrome",
        "chromium",
        "chromium-browser",
        "google chrome",
        "google chrome for testing",
        "google chrome beta",
        "google chrome dev",
        "google chrome canary",
        "headless_shell",
        "chrome-headless-shell",
        "msedge",
    }
)
# Where Playwright looks on Windows, in its order, under each of these folders.
_WINDOWS_CHROME = Path("Google/Chrome/Application/chrome.exe")
_WINDOWS_EDGE = Path("Microsoft/Edge/Application/msedge.exe")


def chrome_executable(path: Path) -> Path | None:
    """Resolve an app bundle or executable; reject incomplete installations."""
    if path.suffix == ".app":
        macos = path / "Contents" / "MacOS"
        if not macos.resolve().is_relative_to(path.resolve()):
            return None
        names = ["Google Chrome", "Chromium"]
        try:
            with (path / "Contents" / "Info.plist").open("rb") as metadata:
                info = plistlib.load(metadata)
            name = info.get("CFBundleExecutable") if isinstance(info, dict) else None
            if isinstance(name, str) and name not in {"", ".", ".."} and "/" not in name:
                names.insert(0, name)
        except FileNotFoundError:
            pass  # A known executable name also works without bundle metadata.
        except (OSError, ValueError, plistlib.InvalidFileException, ExpatError) as exc:
            log.debug("Cannot read Chrome bundle metadata: %s", type(exc).__name__)
        for name in names:
            candidate = macos / name
            # Never let metadata or symlinks select an executable outside the bundle.
            if not candidate.resolve().is_relative_to(macos.resolve()):
                continue
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
        return None
    return path if path.is_file() and os.access(path, os.X_OK) else None


def _windows_install(environment: Mapping[str, str]) -> Path | None:
    """The first Chrome place, else the first Edge place, that holds a usable program."""
    # Chrome can be installed for one person only, without administrator rights.
    local = environment.get("LOCALAPPDATA")
    folders = [*([Path(local)] if local else []), *program_folders(environment)]
    for relative in (_WINDOWS_CHROME, _WINDOWS_EDGE):
        for folder in folders:
            if chrome_executable(folder / relative):
                return folder / relative
    return None


def _installed(
    platform: str, home: Path | None, system_app: Path, environment: Mapping[str, str] | None
) -> Path | None:
    if platform == "darwin":
        apps = (system_app, (home or Path.home()) / "Applications/Google Chrome.app")
        return next((app for app in apps if chrome_executable(app)), None)
    if platform == "win32":
        return _windows_install(os.environ if environment is None else environment)
    return None


def discover_chrome(
    override: Path | None,
    bundled: Path | None,
    *,
    platform: str = sys.platform,
    home: Path | None = None,
    system_app: Path = Path("/Applications/Google Chrome.app"),
    environment: Mapping[str, str] | None = None,
) -> Path | None:
    """Return an app on macOS, otherwise an executable; an override is authoritative.

    Windows prefers an installed Chrome, then Edge (part of Windows 11), then `bundled`.
    """
    if override is not None:
        override = override.expanduser()
        executable = chrome_executable(override)
        if executable is None:
            raise ValueError(f"Chrome override {override} is not a usable app or executable")
        if platform == "darwin" and override.suffix != ".app":
            bundle = next((p for p in override.parents if p.suffix == ".app"), None)
            if bundle is not None and chrome_executable(bundle) == executable:
                return bundle
        return override
    if installed := _installed(platform, home, system_app, environment):
        return installed
    if bundled is not None and chrome_executable(bundled):
        if platform == "darwin":
            return next((p for p in bundled.parents if p.suffix == ".app"), bundled)
        return bundled
    return None
