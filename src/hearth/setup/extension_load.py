"""Walk a person at the terminal through loading the extension, and wait for it."""

import sys
import time
from collections.abc import Callable
from pathlib import Path

from hearth.config.daemon_paths import paths
from hearth.connected_browser.install import stage_path
from hearth.daemon.one_shot import request_sync
from hearth.system.chrome_window import PAGE, copy, show_extensions_page, show_folder
from hearth.tools.service_errors import DaemonUnavailable, ServiceError

WAIT_S = 180
_POLL_S = 2
# An extension that was loaded before needs a moment to find a daemon that just started.
_RETURNING_S = 35
# The store copy's open window looks for hearth every 2 s, and a try takes up to 3 s.
_FIRST_S = 8
# A connected extension reports its access to sites at once; an older build reloads first.
_ACCESS_S = 4
_RELOAD_S = 20

WORKING = "Hearth is on and working in Chrome. It takes later updates by itself."
NOT_YET = (
    "Chrome has not connected yet. Check that the Hearth card in chrome://extensions is there "
    "and switched on, then run hearth browser access on again."
)
OLD_BUILD = (
    "Chrome is connected but still runs an older Hearth. Click the reload arrow on the Hearth "
    "card in chrome://extensions."
)
CHOOSE = (
    "Hearth is connected to Chrome. Go back to Chrome and choose there which sites your agent "
    "may read."
)
NOT_YET_STORE = (
    "Chrome has not connected yet. Open the Hearth window in Chrome, then run "
    "hearth browser access on --from-store again."
)
OPEN_WINDOW = "In Chrome, open Hearth from the extensions menu. It connects by itself."
WAITING = "Waiting up to 3 minutes for Chrome to connect (Ctrl+C to stop)."
LOOKING = "Looking for Hearth in Chrome..."
STOPPED = "Stopped waiting. To check later, run hearth browser status."


def at_terminal() -> bool:
    """A person is there: an agent or a script has no terminal on one of the two."""
    return sys.platform != "win32" and sys.stdin.isatty() and sys.stdout.isatty()


def load_steps(folder: Path, data_dir: Path) -> list[str]:
    """How the person loads the extension: show what Chrome allows, and name what is left."""
    page = show_extensions_page(data_dir)
    shown = show_folder(folder)
    # One clipboard: the address when Chrome could not be sent there, else the folder.
    copied = copy(str(folder) if page == "page" else PAGE)
    lines, steps = [], []
    if page == "page":
        lines.append("Chrome is open on its Extensions page.")
        if copied:
            lines.append("The folder's path is on your clipboard.")
    else:
        where = f"{PAGE} is on your clipboard: " if copied else f"Type {PAGE}: "
        steps.append(f"In Chrome, {where}paste it in the address bar and press Return.")
    steps.append("Turn on Developer mode (switch at the top right), if it is off.")
    if shown:
        steps.append(f'Drag the "{folder.name}" folder from the file window onto that page.')
    else:
        steps.append(f"Click Load unpacked and choose this folder: {folder}")
    lines += [f"{number}. {step}" for number, step in enumerate(steps, 1)]
    if shown:
        keys = "Cmd+Shift+G" if sys.platform == "darwin" else "Ctrl+L"
        lines.append(
            f"If dragging does not work: click Load unpacked, press {keys} and enter {folder}"
        )
    lines.append("If a Hearth card is already there, click its reload arrow instead.")
    lines.append("If it came from the Chrome Web Store, open its window: it connects by itself.")
    return lines


def _status() -> dict[str, object]:
    try:
        state = request_sync("GET", "/v1/browser/status")
    except (OSError, ServiceError, DaemonUnavailable):
        return {}  # the daemon is restarting; the next poll asks again
    return state if isinstance(state, dict) else {}


def _wait(seconds: float, done: str) -> dict[str, object]:
    """Poll until the state has `done` set or the time is up; the last state seen."""
    end = time.monotonic() + seconds
    while True:
        state = _status()
        if state.get(done) or time.monotonic() >= end:
            return state
        time.sleep(_POLL_S)


def _verdict(state: dict[str, object]) -> str:
    if state.get("any_site_active"):
        return WORKING
    if state.get("needs_resource_filter"):
        return OLD_BUILD
    return CHOOSE if state.get("connected") else NOT_YET


def guide(
    folder: Path,
    data_dir: Path,
    *,
    emit: Callable[[str], None],
    headline: str = "",
    about: str = "",
    from_store: bool = False,
) -> None:
    """Say it is on when it is; else open what is needed and wait up to three minutes."""
    try:
        returning = (stage_path(paths()) / "profile-state").exists()
        if not _status().get("connected"):
            emit(LOOKING)  # the longer wait must not look like a hang
        loaded = _wait(_RETURNING_S if returning else _FIRST_S, "connected").get("connected")
        if headline:
            emit(headline)
        if not loaded:
            if about:  # left out when the extension is there already: two lines say it all
                emit(about)
            for line in [OPEN_WINDOW] if from_store else load_steps(folder, data_dir):
                emit(line)
            emit(WAITING)
            if not _wait(WAIT_S, "connected").get("connected"):
                emit(NOT_YET_STORE if from_store else NOT_YET)
                return
        state = _wait(_ACCESS_S, "any_site_active")
        if state.get("needs_resource_filter"):
            state = _wait(_RELOAD_S, "any_site_active")
        emit(_verdict(state))
    except KeyboardInterrupt:
        emit(STOPPED)
