"""What a person could see of a Chrome that hearth started."""

import json
import os
import subprocess
import sys

import psutil
import pytest

from hearth.system import virtual_display
from tests.support.platform import WINDOWS

HIDDEN: dict[str, object] = {"active": False, "frontmost": False, "windows": 0}

needs_hidden_window = pytest.mark.skipif(
    WINDOWS or (sys.platform == "linux" and not virtual_display.available()),
    reason="Chrome has a window nobody sees on macOS, and on Linux with Xvfb",
)

# Reads the launched Chrome's activation, the frontmost app and its on-screen windows.
_STATE = """ObjC.import('AppKit'); ObjC.import('CoreGraphics');
function run(argv) {
    const pid = parseInt(argv[0]);
    const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(pid);
    const front = $.NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier;
    const windows = ObjC.deepUnwrap(ObjC.castRefToObject(
        $.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly, 0)));
    return JSON.stringify({
        active: !app.isNil() && app.active,
        frontmost: front === pid,
        windows: windows.filter(w => w.kCGWindowOwnerPID === pid && w.kCGWindowLayer === 0)
            .length,
    });
}"""


def window_state(pid: int) -> dict[str, object]:
    if sys.platform == "linux":
        process = psutil.Process(pid)
        # A window is out of sight when Chrome draws on an X display that is not the person's.
        own = process.environ().get("DISPLAY") not in {None, os.environ.get("DISPLAY")}
        hidden = own and "--ozone-platform=x11" in process.cmdline()
        return HIDDEN if hidden else {"active": True, "frontmost": True, "windows": 1}
    result = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", _STATE, str(pid)],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
        encoding="utf-8",
    )
    return json.loads(result.stdout)
