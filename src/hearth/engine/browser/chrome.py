"""Select the same usable Chrome for diagnostics and browser startup."""

import logging
import os
import plistlib
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError

log = logging.getLogger(__name__)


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


def discover_chrome(
    override: Path | None,
    bundled: Path | None,
    *,
    platform: str = sys.platform,
    home: Path | None = None,
    system_app: Path = Path("/Applications/Google Chrome.app"),
) -> Path | None:
    """Return an app on macOS, otherwise an executable; an override is authoritative."""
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
    if platform == "darwin":
        for app in (system_app, (home or Path.home()) / "Applications/Google Chrome.app"):
            if chrome_executable(app):
                return app
    if bundled is not None and chrome_executable(bundled):
        if platform == "darwin":
            return next((p for p in bundled.parents if p.suffix == ".app"), bundled)
        return bundled
    return None
