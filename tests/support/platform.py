"""Markers for tests of behaviour that exists on some systems only.

A test that cannot run on Windows says why through one of these, so a skip is never a
silent hole. A Windows form of the same behaviour is tested separately where it exists.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

__all__ = [
    "ABSOLUTE_CWD",
    "SLOW_MACHINE",
    "WINDOWS",
    "fcntl",
    "hidden_window",
    "need_fixture_chrome",
    "needs_connected_browser",
    "needs_fcntl",
    "needs_symlinks",
    "posix_modes",
    "posix_only",
    "posix_processes",
    "posix_shell",
    "unix_sockets",
]

WINDOWS = sys.platform == "win32"

# Multiplies the real seconds a test allows. GitHub's Windows and Linux machines need several
# times as long as a Mac for the same step, and at times stand still for more than a second.
SLOW_MACHINE = 1 if sys.platform == "darwin" else 5

# An absolute folder on every system: "/" on POSIX, "D:\\" on Windows. A request's cwd must be
# absolute, and a bare "/" or "/tmp" is not on Windows (it names no drive).
ABSOLUTE_CWD = Path.cwd().anchor

if WINDOWS:
    # Tests that use it carry `needs_fcntl`.
    fcntl: Any = None
else:
    import fcntl


def _can_link() -> bool:
    """Whether this account may create symbolic links; Windows needs a privilege or a setting."""
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder, "target")
        target.touch()
        try:
            Path(folder, "link").symlink_to(target)
        except (OSError, NotImplementedError):
            return False
    return True


posix_only = pytest.mark.skipif(WINDOWS, reason="POSIX-only behaviour")
posix_modes = pytest.mark.skipif(
    WINDOWS, reason="Windows has no permission bits; a folder's access list keeps files private"
)
posix_processes = pytest.mark.skipif(
    WINDOWS, reason="uses POSIX signals, process groups or inherited descriptors"
)
hidden_window = pytest.mark.skipif(
    WINDOWS, reason="Chrome in a hidden window, started with `open`, is macOS only"
)
posix_shell = pytest.mark.skipif(WINDOWS, reason="runs a script through its #! line")
unix_sockets = pytest.mark.skipif(
    WINDOWS, reason="Windows reaches the daemon over a loopback port, not a Unix socket"
)
needs_fcntl = pytest.mark.skipif(WINDOWS, reason="holds a lock with fcntl, which Windows lacks")
needs_symlinks = pytest.mark.skipif(
    not _can_link(), reason="this account cannot create symbolic links"
)
needs_connected_browser = pytest.mark.skipif(
    WINDOWS,
    reason="The connected browser (reads through your own Chrome) is not offered on Windows",
)


def need_fixture_chrome() -> None:
    """Skip unless this machine can run the Chrome that stands in for the person's own."""
    if WINDOWS or not shutil.which("node"):
        pytest.skip("Requires Chrome for Testing on macOS or Linux, and Node 22+")
    if sys.platform == "linux" and not os.environ.get("DISPLAY"):
        pytest.skip("Requires a desktop or xvfb-run")
