"""Show a person the Chrome extensions page, a folder and a clipboard on macOS or Linux."""

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import psutil

from hearth.system.desktop import session_environment

PAGE = "chrome://extensions"
# The data folder of each build, as `chrome_directories` lists them, and the build's name.
_MAC_APPS = {
    "Google/Chrome": "Google Chrome",
    "Google/Chrome Beta": "Google Chrome Beta",
    "Google/Chrome Dev": "Google Chrome Dev",
    "Google/Chrome Canary": "Google Chrome Canary",
    "Google/ChromeForTesting": "Google Chrome for Testing",
    "Chromium": "Chromium",
}
_LINUX_PROGRAMS = {
    "google-chrome": ("google-chrome", "google-chrome-stable"),
    "google-chrome-beta": ("google-chrome-beta",),
    "google-chrome-unstable": ("google-chrome-unstable",),
    "chromium": ("chromium", "chromium-browser"),
}
Shown = Literal["page", "window", ""]


@dataclass(frozen=True)
class _Running:
    name: str  # the build, such as "Google Chrome"
    app: str  # what `open -a` takes for it
    data_dir: Path | None  # None: the build's usual folder


def _running() -> list[_Running]:
    """The main processes of the Mac builds, the one that started first at the front."""
    found = []
    for process in psutil.process_iter(["exe", "cmdline", "create_time"]):
        exe, command = process.info["exe"] or "", process.info["cmdline"] or []
        app, _, program = exe.partition("/Contents/MacOS/")
        if program not in _MAC_APPS.values() or any(w.startswith("--type=") for w in command):
            continue
        flag = next((w for w in command if w.startswith("--user-data-dir=")), "")
        directory = Path(flag.partition("=")[2]) if flag else None
        # macOS runs an updating Chrome from a temporary copy (`.app.bundle`) `open` cannot use.
        opened = app if app.endswith(".app") else program
        found.append((process.info["create_time"], _Running(program, opened, directory)))
    return [running for _, running in sorted(found, key=lambda item: item[0])]


def _holds(running: _Running, data_dir: Path) -> bool:
    if running.data_dir is not None:
        return running.data_dir == data_dir
    base = Path.home() / "Library/Application Support"
    return any(base / part == data_dir for part, name in _MAC_APPS.items() if name == running.name)


def _ran(command: list[str]) -> bool:
    try:
        done = subprocess.run(command, check=False, capture_output=True, timeout=20)  # noqa: S603
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _show_on_mac(data_dir: Path) -> Shown:
    """Chrome drops a chrome:// address from its command line and takes one from `open`."""
    base = Path.home() / "Library/Application Support"
    usual = next((part for part in _MAC_APPS if base / part == data_dir), None)
    name = _MAC_APPS[usual] if usual else "Google Chrome"
    running = _running()
    theirs = next((r for r in running if _holds(r, data_dir)), None)
    args = [] if usual else ["--args", f"--user-data-dir={data_dir}"]
    if theirs is None:
        # `open` gives a new process the address even while another Chrome runs.
        return "page" if _ran(["open", "-n", "-a", name, PAGE, *args]) else ""
    # macOS hands an address to the Chrome that started first, which can be an automated one.
    if next(r for r in running if r.name == theirs.name) == theirs:
        return "page" if _ran(["open", "-a", theirs.app, PAGE]) else ""
    # A second start with the same data folder only asks the running Chrome for a window.
    return "window" if _ran(["open", "-n", "-a", theirs.app, *args]) else ""


def _start(command: list[str], environment: dict[str, str]) -> bool:
    try:
        subprocess.Popen(  # noqa: S603 - a program found on PATH; paths are arguments
            command,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # Ctrl+C in the terminal leaves it open
        )
    except OSError:
        return False
    return True


def _show_on_linux(data_dir: Path) -> Shown:
    """Chrome on Linux has only its command line, so the person pastes the address."""
    environment = session_environment()
    config = Path(
        os.getenv("CHROME_CONFIG_HOME") or os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config"
    )
    usual = data_dir.parent == config and data_dir.name in _LINUX_PROGRAMS
    names = _LINUX_PROGRAMS[data_dir.name if usual else "google-chrome"]
    program = next((found for n in names if (found := shutil.which(n))), None)
    if environment is None or program is None:
        return ""
    args = [] if usual else [f"--user-data-dir={data_dir}"]
    return "window" if _start([program, *args], environment) else ""


def show_extensions_page(data_dir: Path) -> Shown:
    """'page': it is open. 'window': Chrome is up and needs the address. '': neither."""
    return _show_on_mac(data_dir) if sys.platform == "darwin" else _show_on_linux(data_dir)


def show_folder(folder: Path) -> bool:
    """Open the file manager where `folder` can be dragged."""
    if sys.platform == "darwin":
        return _ran(["open", "-R", str(folder)])  # its parent, with the folder selected
    environment, program = session_environment(), shutil.which("xdg-open")
    if environment is None or program is None:
        return False
    return _start([program, str(folder.parent)], environment)


def _clipboard_command() -> list[str] | None:
    if sys.platform == "darwin":
        return ["pbcopy"]
    if os.getenv("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return ["wl-copy"]
    return ["xclip", "-selection", "clipboard"] if shutil.which("xclip") else None


def copy(text: str) -> bool:
    command = _clipboard_command()
    if command is None:
        return False
    try:
        subprocess.run(  # noqa: S603 - a fixed program; the text goes to its input
            command,
            input=text,
            text=True,
            encoding="utf-8",
            # wl-copy and xclip stay behind to serve the text: a captured pipe would never close.
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "LC_CTYPE": "UTF-8"},
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True
