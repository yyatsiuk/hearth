"""A screen in memory for Chrome on Linux: an ordinary browser window that nobody sees.

More sites refuse headless Chrome than a Chrome with a window (docs/DESIGN.md section 5,
Browser tier). macOS can start an application hidden; Linux cannot, but Xvfb, a small
package of every distribution, is a display server that draws into memory. Each Chrome gets
one of its own, on a random number and behind a random key, so it never appears on the person's
desktop and no other account can look at it. Xvfb exits when Chrome, its only client, does.
"""

import asyncio
import contextlib
import os
import secrets
import select
import shutil
import struct
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from hearth.cleanup import finish_cleanup

_PROGRAM = "Xvfb"
_START_S = 10.0
_STOP_S = 2.0
_KEY_KIND = b"MIT-MAGIC-COOKIE-1"
# hearth chooses the number. Xvfb would take the lowest free one, which a desktop that starts
# later expects for itself, and `-displayfd` turns off the lock file that would warn it
# (xorg-server 21.1, os/utils.c). Desktops count from 0 and SSH from 10, far below this range.
_NUMBERS = range(1000, 59000)
_SOCKETS = Path("/tmp/.X11-unix")  # noqa: S108 - where every X server listens
# What ties a program to the person's own desktop.
_DESKTOP = frozenset({"DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "XAUTHORITY"})
# No such address: without one Chrome would look for the bus itself, and a page that plays sound
# would appear among the person's media controls.
_NO_BUS = "disabled:"


def available() -> bool:
    return sys.platform == "linux" and shutil.which(_PROGRAM) is not None


@dataclass(frozen=True)
class VirtualDisplay:
    process: subprocess.Popen[bytes]
    environment: Mapping[str, str]  # the whole environment of a program that draws on it
    _folder: tempfile.TemporaryDirectory[str]

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(_STOP_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self._folder.cleanup()


def _write_key(path: Path) -> None:
    """One Xauthority entry that fits any host and display number (family 65535, FamilyWild)."""
    fields = (b"", b"", _KEY_KIND, secrets.token_bytes(16))
    entry = struct.pack(">H", 0xFFFF) + b"".join(struct.pack(">H", len(f)) + f for f in fields)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(entry)


def _ready(reader: int) -> bool:
    """Whether Xvfb said that it accepts clients, rather than ended or stayed silent."""
    said = b""
    # Xvfb writes its number and the line's end one after the other, and ends with an error if
    # the pipe closes between the two.
    while not said.endswith(b"\n"):
        ready, _, _ = select.select([reader], [], [], _START_S)
        if not ready or not (part := os.read(reader, 32)):
            return False
        said += part
    return True


def _free_number() -> int:
    while True:
        number = secrets.choice(_NUMBERS)
        if not (_SOCKETS / f"X{number}").exists():
            return number


def start(width: int, height: int) -> VirtualDisplay:
    """Start a private display. Raises OSError, with Xvfb's own reason, when it cannot."""
    program = shutil.which(_PROGRAM)
    if program is None:
        raise OSError(f"{_PROGRAM} is not installed")
    folder = tempfile.TemporaryDirectory(prefix="hearth-display-")
    key, log = Path(folder.name, "key"), Path(folder.name, "log")
    number = _free_number()
    kept = {name: value for name, value in os.environ.items() if name not in _DESKTOP}
    own = {"DISPLAY": f":{number}", "XAUTHORITY": str(key), "DBUS_SESSION_BUS_ADDRESS": _NO_BUS}
    reader, writer = os.pipe()
    display: VirtualDisplay | None = None
    try:
        _write_key(key)
        with log.open("wb") as output:
            process = subprocess.Popen(  # noqa: S603 - a fixed program and arguments
                [
                    program,
                    f":{number}",
                    *("-displayfd", str(writer)),
                    *("-screen", "0", f"{width}x{height}x24"),
                    *("-auth", str(key)),
                    *("-nolisten", "tcp"),
                    "-terminate",
                ],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                pass_fds=(writer,),
            )
        display = VirtualDisplay(process, {**kept, **own}, folder)
        os.close(writer)
        writer = -1
        if not _ready(reader):
            said = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            raise OSError(
                f"{_PROGRAM} did not start: {said[-1][:200] if said else 'no reason given'}"
            )
    except BaseException:
        folder.cleanup() if display is None else display.stop()
        raise
    finally:
        os.close(reader)
        if writer >= 0:
            os.close(writer)
    return display


async def open_display(width: int, height: int) -> VirtualDisplay:
    """`start` off the event loop; a cancelled caller leaves no display behind."""
    starting = asyncio.create_task(asyncio.to_thread(start, width, height))
    try:
        return await asyncio.shield(starting)
    except asyncio.CancelledError:
        await finish_cleanup(_discard(starting))
        raise


async def _discard(starting: asyncio.Task[VirtualDisplay]) -> None:
    with contextlib.suppress(OSError):  # It did not start, so there is nothing to stop.
        display = await starting
        await asyncio.to_thread(display.stop)
