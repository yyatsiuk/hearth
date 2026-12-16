"""`hearth unlock <url>`: a person passes a site's check once; hearth keeps what the site set.

hearth never clicks, types or solves anything here, and it does not drive the window: the
person passes the check in an ordinary Chrome, closes it, and hearth then stores the cookies
the site set there as a pass. Whether the check was passed shows in the read that follows.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from hearth.config import Settings, paths
from hearth.engine.browser.chrome import XVFB_INSTALL, runs_hidden
from hearth.engine.browser.passes import Pass, PassStore, site_cookies, site_of
from hearth.models import Document
from hearth.output.render import render_header
from hearth.ports import Gatekeeper
from hearth.system import desktop
from hearth.system.files import open_nofollow
from hearth.system.locks import try_lock

# What a fresh read must show before a window opens: a page a person could pass. A login is
# an account, not a check; a missing page, an error or a rate limit has nothing to pass.
_NOTHING_TO_PASS = {
    "not_found": "the page was not found",
    "error": "the page could not be read",
    "unsupported": "hearth cannot read this file type",
}
Outcome = Literal["passed", "closed", "timeout"]
_COPY_WARNINGS = frozenset({"archived_copy", "open_copy"})


class Window(Protocol):
    """The window the person works in. hearth does not drive it or look into it."""

    async def wait_done(self, timeout_s: float) -> Outcome: ...

    async def cookies(self) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class UnlockDeps:
    gate: Gatekeeper
    store: PassStore
    # A fresh, normal read through the daemon (it carries any pass the site has).
    read: Callable[[str], Awaitable[Document]]
    window: Callable[[str], AbstractAsyncContextManager[Window]]
    say: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic


def display_problem(settings: Settings) -> str | None:
    """Why a window cannot be shown here, or None."""
    if sys.platform == "win32":
        return "hearth unlock needs macOS or Linux: on Windows hearth reads in headless Chrome."
    if settings.browser.mode == "headless":
        return "hearth unlock needs browser.mode hidden or auto; headless Chrome cannot use a pass."
    if sys.platform == "linux":
        return _linux_display_problem(settings)
    try:
        session = subprocess.run(
            ["/bin/launchctl", "managername"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        session = ""
    # "Aqua" is a logged-in desktop session; SSH and background sessions have no screen.
    if session != "Aqua":
        return "No display: hearth unlock needs the Mac's logged-in desktop, not an SSH session."
    return None


def _linux_display_problem(settings: Settings) -> str | None:
    if not runs_hidden(settings.browser):
        return (
            "hearth unlock needs Xvfb, which gives hearth's own Chrome a window: headless Chrome "
            f"cannot use a pass. Run {XVFB_INSTALL}, then hearth daemon stop."
        )
    if not desktop.present():
        return "No display: hearth unlock needs your logged-in desktop, and none was found here."
    return None


@contextmanager
def single_unlock() -> Iterator[bool]:
    """True while this process holds the one unlock slot of this hearth home."""
    path = paths().home / "unlock.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = open_nofollow(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        yield try_lock(descriptor)
    finally:
        os.close(descriptor)


def minutes(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 120 else f"{round(minutes / 60)} h"


# Longer than any check vendor honours a clearance: the cookie's own date says nothing then.
_OWN_DATE_MEANS_SOMETHING_S = 2 * 24 * 3600


def pass_line(made: Pass, now: float | None = None) -> str:
    now = time.time() if now is None else now
    if made.expires - now > _OWN_DATE_MEANS_SOMETHING_S:
        # Cloudflare's cookie is dated a year ahead while the site honours it for as long
        # as its owner set (30 minutes by default).
        return (
            f"Pass stored for {made.site}. The site decides how long it holds (often 30 "
            "minutes); when it stops working hearth removes it and says so."
        )
    when = datetime.fromtimestamp(made.expires).astimezone().strftime("%Y-%m-%d %H:%M")
    return f"Pass stored for {made.site}; it expires {when} (in {minutes(made.expires - now)})."


async def refusal(url: str, gate: Gatekeeper) -> str | None:
    """Why host policy forbids an unlock of ``url``, or None."""
    admission = await gate.allows(url)
    if not admission.allowed:
        return f"Refused: {(admission.reason or 'denied by host policy').rstrip('.')}."
    if not admission.retry_on_block:
        return (
            "Refused: the host policy for this site says a blocked page must not be retried "
            "(retry_on_block = false)."
        )
    return None


def not_passable(document: Document) -> str | None:
    """Why a fresh read shows nothing a person could pass, or None."""
    if document.status == "login_wall":
        return "Refused: this page needs a login; unlock is for checks and consent dialogs."
    if document.status in _NOTHING_TO_PASS:
        return f"Nothing to unlock: {_NOTHING_TO_PASS[document.status]} ({document.status})."
    if document.block and document.block.kind == "rate_limited":
        return "Nothing to unlock: the site is rate limiting; wait for its reset time."
    return None


async def unlock(url: str, timeout_s: float, deps: UnlockDeps) -> int:
    """Run one unlock and return the exit code. Every outcome is said in one line or two."""
    if refused := await refusal(url, deps.gate):
        deps.say(refused)
        return 1
    with single_unlock() as mine:
        if not mine:
            deps.say("Refused: another hearth unlock is in progress; finish or cancel it first.")
            return 1
        first = await deps.read(url)
        # A copy read in its place means the page itself was blocked or gone.
        if first.ok and not is_copy(first):
            deps.say(f"{url} reads fine; nothing to unlock.")
            return 0
        if reason := not_passable(first):
            deps.say(reason)
            return 1
        return await _in_window(url, timeout_s, deps)


def is_copy(document: Document) -> bool:
    return bool(_COPY_WARNINGS.intersection(document.diagnostics.warnings))


async def _in_window(url: str, timeout_s: float, deps: UnlockDeps) -> int:
    site = site_of(url)
    async with deps.window(url) as window:
        deps.say(
            f"An ordinary Chrome window opened on {site}; hearth does not control it.\n"
            "Pass the check there. The window closes by itself once the site has cleared "
            "you (it can take half a minute); if it stays open with the page showing, close "
            f"it yourself. It waits up to {minutes(timeout_s)}. Press Ctrl-C to cancel."
        )
        outcome = await window.wait_done(timeout_s)
        if outcome == "passed":
            deps.say("The site cleared you; closing the window.")
        elif outcome == "timeout":
            deps.say(f"The window was still open after {minutes(timeout_s)}; closing it.")
        cookies = await window.cookies()
    return await _store_and_read(url, site, cookies, deps)


async def _store_and_read(
    url: str, site: str, cookies: list[dict[str, Any]], deps: UnlockDeps
) -> int:
    kept = site_cookies(cookies, (site,), time.time())
    if not kept:
        deps.say("The site set no cookie in that window; nothing stored.")
        return 1
    names = ", ".join(sorted({cookie.name for cookie in kept}))
    deps.say(f"The window left {len(kept)} cookie(s) for {site}: {names}.")
    made = await asyncio.to_thread(deps.store.save, site, (), kept)
    # Whether the check was passed shows here: the reader reads the page with the pass.
    document = await deps.read(url)
    deps.say(render_header(document))
    current = await asyncio.to_thread(deps.store.for_host, site)
    # An older pass for a related host can apply too; report the one this unlock made.
    mine = next((item for item in current if item.created == made.created), None)
    if mine is None:
        deps.say("The pass did not work in hearth's reader and was removed.")
        return 1
    deps.say(pass_line(mine))
    return 0 if document.ok and not is_copy(document) else 1
