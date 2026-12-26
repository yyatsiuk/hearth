"""The one question of `hearth setup` about the person's own Chrome."""

import sys
from collections.abc import Callable

from hearth.config import Settings
from hearth.connected_browser.install import chrome_directories
from hearth.connected_browser.status import decided
from hearth.setup.chrome_access import turn_on_guided
from hearth.tools.service_errors import DaemonUnavailable, ServiceError

_LATER = "Optional: hearth browser access on enables signed-in reads through your Chrome."
_WHY = (
    "Optional: some sites, mostly online shops, refuse hearth's own browser but open in your "
    "Chrome."
)
_MEANS = (
    "If you turn this on, any agent that uses hearth can read pages as you, signed in, except on "
    "sites like banks, mail and health portals (hearth has a list; it cannot know every private "
    "site)."
)


def should_ask(emit: Callable[[str], None], *, ready: bool) -> bool:
    """Whether a person is there to answer and has not decided; otherwise name the command."""
    if sys.platform == "win32":
        return False
    if not (ready and sys.stdin.isatty() and sys.stdout.isatty() and chrome_directories()):
        emit(_LATER)
        return False
    return not decided(Settings())


def ask_own_chrome(emit: Callable[[str], None]) -> None:
    """One question, default no. Asked last, so the steps after a yes stay on the screen."""
    emit(_WHY)
    emit(_MEANS)
    try:
        answer = input("Let hearth read through your Chrome? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() not in {"y", "yes"}:
        emit("Left off. To turn it on later, run hearth browser access on.")
        return
    _turn_on(lambda: turn_on_guided(emit), emit)


def connect_store_copy(emit: Callable[[str], None]) -> None:
    """The setup page of the Chrome Web Store copy asked for this run: no question is left."""
    _turn_on(lambda: turn_on_guided(emit, from_store=True), emit)


def _turn_on(run: Callable[[], None], emit: Callable[[str], None]) -> None:
    try:
        run()
    except (OSError, ValueError, ServiceError, DaemonUnavailable) as exc:
        # The rest of the setup stands.
        emit(f"Not turned on. {exc}")
