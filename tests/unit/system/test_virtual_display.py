"""The private screen Chrome draws on under Linux, with a stand-in for Xvfb."""

import asyncio
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from hearth.system import virtual_display
from tests.support.platform import posix_shell

pytestmark = posix_shell

# Says that it is ready as Xvfb does, the number first and the end of the line after it, then
# runs until it is stopped.
WORKS = f"""#!{sys.executable}
import os, pathlib, sys, time

arguments = sys.argv[1:]
pathlib.Path(__file__).with_name("arguments").write_text(" ".join(arguments), encoding="utf-8")
ready = int(arguments[arguments.index("-displayfd") + 1])
os.write(ready, b"73")
time.sleep(0.2)
os.write(ready, b"\\n")
time.sleep(60)
"""
FAILS = """#!/bin/sh
echo "starting" >&2
echo "(EE) Cannot establish any listening sockets" >&2
exit 1
"""


def _xvfb(folder: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> Path:
    program = folder / "Xvfb"
    program.write_text(script, encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return folder


def test_a_program_on_the_display_cannot_reach_the_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _xvfb(tmp_path, monkeypatch, WORKS)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS"):
        monkeypatch.setenv(name, "the person's own")
    monkeypatch.setenv("LANG", "uk_UA.UTF-8")
    display = virtual_display.start(1280, 900)
    try:
        environment = display.environment
        assert "WAYLAND_DISPLAY" not in environment
        assert environment["DBUS_SESSION_BUS_ADDRESS"] == "disabled:"
        assert environment["LANG"] == "uk_UA.UTF-8"
        key = Path(environment["XAUTHORITY"])
        assert key.stat().st_mode & 0o077 == 0
        arguments = (folder / "arguments").read_text(encoding="utf-8").split()
        assert arguments[0] == environment["DISPLAY"]
        # Without -auth, every account of the machine may connect to the screen.
        assert arguments[arguments.index("-auth") + 1] == str(key)
        assert "-terminate" in arguments and "1280x900x24" in arguments
    finally:
        display.stop()
    assert display.process.returncode is not None and not key.exists()


def test_a_number_in_use_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _xvfb(tmp_path, monkeypatch, WORKS)
    (tmp_path / "X5").touch()  # another program's screen
    monkeypatch.setattr(virtual_display, "_SOCKETS", tmp_path)
    monkeypatch.setattr(virtual_display, "_NUMBERS", range(5, 7))
    display = virtual_display.start(1280, 900)
    display.stop()
    assert display.environment["DISPLAY"] == ":6"


def test_the_display_can_finish_saying_that_it_is_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Closed after the number, the pipe ended Xvfb under Chrome: 57 of 75 started in threes.
    _xvfb(tmp_path, monkeypatch, WORKS)
    display = virtual_display.start(1280, 900)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            display.process.wait(0.5)
    finally:
        display.stop()


def test_the_key_file_is_one_entry_for_any_display(tmp_path: Path) -> None:
    virtual_display._write_key(tmp_path / "key")
    entry = (tmp_path / "key").read_bytes()
    family, address, number, kind = struct.unpack(">HHHH", entry[:8])
    assert (family, address, number) == (0xFFFF, 0, 0)
    assert entry[8 : 8 + kind] == b"MIT-MAGIC-COOKIE-1"
    assert entry[8 + kind :][:2] == b"\x00\x10" and len(entry) == 8 + kind + 2 + 16


def test_a_display_that_cannot_start_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _xvfb(tmp_path, monkeypatch, FAILS)
    with pytest.raises(OSError, match="Cannot establish any listening sockets"):
        virtual_display.start(1280, 900)


async def test_a_cancelled_start_leaves_no_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _xvfb(tmp_path, monkeypatch, WORKS)
    started: list[virtual_display.VirtualDisplay] = []
    real = virtual_display.start

    def start(width: int, height: int) -> virtual_display.VirtualDisplay:
        started.append(real(width, height))
        return started[-1]

    monkeypatch.setattr(virtual_display, "start", start)
    opening = asyncio.create_task(virtual_display.open_display(1280, 900))
    await asyncio.sleep(0)
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await opening
    # Nothing is left for later: hearth may be on its way out, and its event loop with it.
    assert started[0].process.returncode is not None


def test_only_linux_uses_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _xvfb(tmp_path, monkeypatch, WORKS)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert not virtual_display.available()
    monkeypatch.setattr(sys, "platform", "linux")
    assert virtual_display.available()
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))
    assert not virtual_display.available()
