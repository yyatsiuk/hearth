"""A Chrome for the browser tests that cannot appear on a developer's screen.

On macOS hearth starts its hidden Chrome as an app, which has a Dock icon and can come to the
front. The tests start this app instead: the same Chrome with the same arguments, without windows.
`HEARTH_VISIBLE_TESTS=1` runs them with the app itself.
"""

import os
import plistlib
import shlex
import sys
import tempfile
from pathlib import Path

import pytest

from hearth.engine.browser.chrome import chrome_executable, discover_chrome

VISIBLE = os.environ.get("HEARTH_VISIBLE_TESTS") == "1"

needs_the_app = pytest.mark.skipif(
    sys.platform == "darwin" and not VISIBLE,
    reason="starts Chrome as an app on this screen; run with HEARTH_VISIBLE_TESTS=1",
)


def screenless_chrome() -> Path | None:
    """The app to use instead of Chrome, or None where Chrome shows nothing anyway."""
    if sys.platform != "darwin" or VISIBLE:
        return None
    installed = discover_chrome(None, None)
    executable = chrome_executable(installed) if installed else None
    if executable is None:
        return None
    # One fixed place: macOS keeps a record of every app it has started.
    contents = Path(tempfile.gettempdir()) / "hearth-tests" / "Screenless Chrome.app" / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    _write(
        contents / "MacOS" / "Google Chrome",
        f'#!/bin/sh\nexec {shlex.quote(str(executable))} --headless=new "$@"\n'.encode(),
    )
    _write(
        contents / "Info.plist",
        plistlib.dumps(
            {
                "CFBundleExecutable": "Google Chrome",
                "CFBundleIdentifier": "org.hearth.tests.screenless-chrome",
                "CFBundlePackageType": "APPL",
                "LSBackgroundOnly": True,
            }
        ),
    )
    return contents.parent


def _write(path: Path, content: bytes) -> None:
    # Several test processes may do this at once, while Chrome starts from it.
    if path.is_file() and path.read_bytes() == content:
        return
    part = path.with_name(f".{path.name}.{os.getpid()}")
    part.write_bytes(content)
    part.chmod(0o755)
    part.replace(path)
