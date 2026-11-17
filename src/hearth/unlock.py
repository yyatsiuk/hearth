"""`hearth unlock <url>`: a person passes a site's check once; hearth keeps what the site set.

hearth never clicks, types or solves anything here. It opens one window on the page, watches
it about once a second with the ordinary block detection, and stores the site's cookies as a
pass when the page reads as content.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from hearth.config import Settings, paths
from hearth.models import Document
from hearth.output import render_header
from hearth.passes import Pass, PassStore, site_cookies, site_of
from hearth.ports import Gatekeeper

# What a fresh read must show before a window opens: a page a person could pass. A login is
# an account, not a check; a missing page, an error or a rate limit has nothing to pass.
_NOTHING_TO_PASS = {
    "not_found": "the page was not found",
    "error": "the page could not be read",
    "unsupported": "hearth cannot read this file type",
}
# A check settles into content and stays there; one good look can be a page mid-reload.
_STABLE_LOOKS = 2
_LOOK_INTERVAL_S = 1.0

Outcome = Literal["passed", "timeout", "closed"]


class Window(Protocol):
    @property
    def closed(self) -> bool: ...

    @property
    def final_url(self) -> str: ...

    async def look(self) -> Document | None: ...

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
    if sys.platform != "darwin":
        return "hearth unlock needs macOS: it opens hearth's Chrome in a window on this screen."
    if settings.browser.mode == "headless":
        return "hearth unlock needs browser.mode hidden or auto; headless Chrome cannot use a pass."
    try:
        session = subprocess.run(
            ["/bin/launchctl", "managername"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        session = ""
    # "Aqua" is a logged-in desktop session; SSH and background sessions have no screen.
    if session != "Aqua":
        return "No display: hearth unlock needs the Mac's logged-in desktop, not an SSH session."
    return None


@contextmanager
def single_unlock() -> Iterator[bool]:
    """True while this process holds the one unlock slot of this hearth home."""
    path = paths().home / "unlock.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


async def wait_for_pass(
    window: Window, timeout_s: float, clock: Callable[[], float] = time.monotonic
) -> Outcome:
    """Watch until the page reads as content twice in a row, the window closes, or time ends."""
    deadline = clock() + timeout_s
    good = 0
    while clock() < deadline:
        if window.closed:
            return "closed"
        seen = await window.look()
        if window.closed:
            return "closed"
        content = seen is not None and seen.ok and "thin_content" not in seen.diagnostics.warnings
        good = good + 1 if content else 0
        if good >= _STABLE_LOOKS:
            return "passed"
        await asyncio.sleep(max(0.0, min(_LOOK_INTERVAL_S, deadline - clock())))
    return "timeout"


def _minutes(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 120 else f"{round(minutes / 60)} h"


def pass_line(made: Pass, now: float | None = None) -> str:
    now = time.time() if now is None else now
    when = datetime.fromtimestamp(made.expires).astimezone().strftime("%Y-%m-%d %H:%M")
    return f"Pass stored for {made.site}; it expires {when} (in {_minutes(made.expires - now)})."


async def _refusal(url: str, deps: UnlockDeps) -> str | None:
    admission = await deps.gate.allows(url)
    if not admission.allowed:
        return f"Refused: {(admission.reason or 'denied by host policy').rstrip('.')}."
    if not admission.retry_on_block:
        return (
            "Refused: the host policy for this site says a blocked page must not be retried "
            "(retry_on_block = false)."
        )
    return None


def _not_passable(document: Document) -> str | None:
    if document.status == "login_wall":
        return "Refused: this page needs a login; unlock is for checks and consent dialogs."
    if document.status in _NOTHING_TO_PASS:
        return f"Nothing to unlock: {_NOTHING_TO_PASS[document.status]} ({document.status})."
    if document.block and document.block.kind == "rate_limited":
        return "Nothing to unlock: the site is rate limiting; wait for its reset time."
    return None


async def unlock(url: str, timeout_s: float, deps: UnlockDeps) -> int:
    """Run one unlock and return the exit code. Every outcome is said in one line or two."""
    if refused := await _refusal(url, deps):
        deps.say(refused)
        return 1
    with single_unlock() as mine:
        if not mine:
            deps.say("Refused: another hearth unlock is in progress; finish or cancel it first.")
            return 1
        first = await deps.read(url)
        if first.ok:
            deps.say(f"{url} reads fine; nothing to unlock.")
            return 0
        if reason := _not_passable(first):
            deps.say(reason)
            return 1
        return await _in_window(url, timeout_s, deps)


async def _in_window(url: str, timeout_s: float, deps: UnlockDeps) -> int:
    site = site_of(url)
    async with deps.window(url) as window:
        deps.say(
            f"A Chrome window opened on {site}. Pass the check there; hearth only watches.\n"
            f"This continues by itself once the page shows its content (up to "
            f"{_minutes(timeout_s)}). Press Ctrl-C or close the window to cancel."
        )
        outcome = await wait_for_pass(window, timeout_s, deps.clock)
        cookies = await window.cookies() if outcome == "passed" else []
        final_host = urlsplit(window.final_url).hostname or site
    if outcome == "timeout":
        deps.say(f"No pass: the page did not show its content within {_minutes(timeout_s)}.")
        return 1
    if outcome == "closed":
        deps.say("No pass: the window was closed. Nothing was stored.")
        return 1
    return await _store_and_read(url, site, final_host, cookies, deps)


async def _store_and_read(
    url: str, site: str, final_host: str, cookies: list[dict[str, Any]], deps: UnlockDeps
) -> int:
    kept = site_cookies(cookies, (site, final_host), time.time())
    if not kept:
        deps.say("The page opened, but the site set no cookie hearth could keep; nothing stored.")
        return 1
    made = await asyncio.to_thread(deps.store.save, site, (final_host,), kept)
    document = await deps.read(url)
    deps.say(render_header(document))
    current = await asyncio.to_thread(deps.store.for_host, site)
    # An older pass for a related host can apply too; report the one this unlock made.
    mine = next((item for item in current if item.created == made.created), None)
    if mine is None:
        deps.say("The pass did not work in hearth's reader and was removed.")
        return 1
    deps.say(pass_line(mine))
    return 0 if document.ok else 1
