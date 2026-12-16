"""The person's own Linux desktop: where a window for them opens, and how to alert them.

The daemon can run without knowing the desktop: an agent may start it with only a few
variables (Python's MCP SDK passes on six), and so does a terminal over SSH. A desktop
session tells the person's systemd where its display is, so that is asked second.
"""

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

_DISPLAYS = ("WAYLAND_DISPLAY", "DISPLAY")
# What a program needs to open a window or post a notification on that desktop.
_SESSION = (*_DISPLAYS, "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


def present() -> bool:
    """Whether hearth can show a person a window. On macOS that is asked when one opens."""
    return sys.platform != "linux" or session_environment() is not None


def session_environment() -> dict[str, str] | None:
    """The environment for a program on the person's desktop, or None when there is none."""
    if _reachable(os.environ):
        return dict(os.environ)
    told = {name: value for name, value in _systemd().items() if name in _SESSION}
    kept = {name: value for name, value in os.environ.items() if name not in _DISPLAYS}
    found = {**kept, **told}
    return found if _reachable(found) else None


def _systemd() -> dict[str, str]:
    program = shutil.which("systemctl")
    if program is None or sys.platform == "win32":
        return {}
    # The address of the person's systemd. A login always has this folder.
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    try:
        listing = subprocess.run(  # noqa: S603 - a fixed program and arguments
            [program, "--user", "show-environment"],
            env={**os.environ, "XDG_RUNTIME_DIR": runtime},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}  # no systemd for this person: a container, or another init system
    found = dict(line.split("=", 1) for line in listing.splitlines() if "=" in line)
    # Values with special characters are printed in the shell's $'...' form.
    return {n: v for n, v in found.items() if not v.startswith("$'")} | {"XDG_RUNTIME_DIR": runtime}


def _reachable(environment: Mapping[str, str]) -> bool:
    """Whether a display named there exists; a variable can outlive the session that set it."""
    wayland = environment.get("WAYLAND_DISPLAY")
    if wayland and Path(environment.get("XDG_RUNTIME_DIR", "/"), wayland).is_socket():
        return True
    host, _, number = environment.get("DISPLAY", "").rpartition(":")
    if not number:
        return False
    # A display on another host is one that SSH forwards (localhost:10.0).
    return bool(host) or Path(f"/tmp/.X11-unix/X{number.partition('.')[0]}").is_socket()  # noqa: S108


def notify(title: str, message: str) -> None:
    """Post a desktop notification. Raises OSError or SubprocessError when it cannot."""
    program = shutil.which("notify-send")
    environment = session_environment()
    if program is None or environment is None:
        raise FileNotFoundError("notify-send" if program is None else "a desktop session")
    subprocess.run(  # noqa: S603 - a fixed program; the text is an argument
        [program, "--app-name=hearth", "--urgency=critical", "--", title, message],
        env=environment,
        capture_output=True,
        check=True,
        timeout=10,
    )
