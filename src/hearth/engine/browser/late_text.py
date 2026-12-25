"""Text that comes after a reading that had none (docs/DESIGN.md section 5, Settle).

The same holds for a reading that found only a consent window. Nothing on the page is clicked.

A page is settled once its text is still and its load event has fired. A page that a script
draws can be both while the request for its text is still open: only its menus are on screen,
or nothing. Of ten reads of one such page four came back empty (2026-12-24); the text arrived
0.3 s after the last. The reading's own verdict tells such a page from one that is finished, so
the wait is here, after it, and costs a reading with text nothing. The page stays open and is
never loaded again by the reader.
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any

from playwright.async_api import CDPSession, Error, Page

from hearth.engine.browser.reader_world import reader_world
from hearth.models import Document

# Requests that can bring a page its text: its data, the scripts that draw it, the page itself.
_KINDS = frozenset({"XHR", "Fetch", "Script", "Document"})
# A script works on an answer, or pauses, before it draws or asks again: a page that replaces
# itself after two posts left up to 1.4 s between them (2026-12-24).
QUIET_S = 1.5
# An empty page whose request never ends is held no longer than one more load would take.
MAX_WAIT_S = 4.0
_SAMPLE_S = 0.1
# What a settle, a capture and an extraction need after the wait.
_READ_S = 1.0
_SHOWN = "() => [performance.timeOrigin, (document.body?.innerText || '').trim().length]"


class PageActivity:
    """The main frame's own open requests, and when the last one was answered."""

    def __init__(self) -> None:
        self._open: dict[str, str] = {}
        self._first: str | None = None  # the page itself; its own answer is no sign of more
        self._answered_at: float | None = None

    def watch(self, session: CDPSession, frame: str) -> None:
        def sent(event: dict[str, Any]) -> None:
            if event.get("frameId") == frame and event.get("type") in _KINDS:
                self._first = self._first or event["requestId"]
                self._open[event["requestId"]] = event["type"]

        session.on("Network.requestWillBeSent", sent)
        session.on("Network.loadingFinished", self._finished)
        session.on("Network.loadingFailed", self._failed)

    def _finished(self, event: dict[str, Any]) -> None:
        if self._open.pop(event["requestId"], None) and event["requestId"] != self._first:
            self._answered_at = time.monotonic()

    def _failed(self, event: dict[str, Any]) -> None:
        # A refused or failed request brings no text.
        self._open.pop(event["requestId"], None)

    @property
    def replacing(self) -> bool:
        """The page is on its way to another document."""
        return "Document" in self._open.values()

    @property
    def busy(self) -> bool:
        return bool(self._open) or (
            self._answered_at is not None and time.monotonic() - self._answered_at < QUIET_S
        )

    def answered_since(self, moment: float) -> bool:
        return self._answered_at is not None and self._answered_at >= moment


def behind_window(document: Document) -> bool:
    """A consent window is all the reading found; the page's text may not have come yet."""
    return document.block is not None and document.block.kind == "consent_required"


def without_text(document: Document) -> bool:
    return behind_window(document) or (
        document.block is not None and document.block.kind == "not_rendered"
    )


class LateText:
    """The time one read may wait for text after it had none, over all its waits."""

    def __init__(self, page: Page, activity: PageActivity, max_s: float) -> None:
        self._page = page
        self._activity = activity
        self._start = time.monotonic()
        self._max_s = max_s
        self._replaced = False

    def _time_left(self, deadline: Callable[[], float]) -> bool:
        now = time.monotonic()
        # A page that gives way to another document is not an empty one.
        self._replaced = self._replaced or self._activity.replacing
        limit = self._max_s if self._replaced else min(MAX_WAIT_S, self._max_s)
        return now - self._start < limit and now + _READ_S < deadline()

    async def came(self, captured_at: float, deadline: Callable[[], float]) -> bool:
        """Wait while the page is busy; whether to read again what was captured at that time."""
        if not self._activity.busy:
            return False
        before = await self._sample()
        while self._activity.busy:
            if not self._time_left(deadline):
                return False
            await asyncio.sleep(_SAMPLE_S)
            shown = await self._sample()
            if shown is not None and shown[1] and shown != before:
                return True
        # Text can come while the reading was made, before the first look here.
        return self._time_left(deadline) and self._activity.answered_since(captured_at)

    async def quieted(self, captured_at: float, deadline: Callable[[], float]) -> bool:
        """Wait until the page is quiet or its time is up; whether to read it again.

        Behind a consent window the window's own text is already there, so the first change of
        text can be the frame of a page whose text is still to come.
        """
        if not self._activity.busy:
            return False
        waited = False
        while self._activity.busy and self._time_left(deadline):
            waited = True
            await asyncio.sleep(_SAMPLE_S)
        return (
            (waited or self._time_left(deadline))
            and time.monotonic() + _READ_S < deadline()
            and self._activity.answered_since(captured_at)
        )

    async def _sample(self) -> list[float] | None:
        """The document's own start and its text length; None while it is being replaced."""
        try:
            async with asyncio.timeout(1.0), reader_world(self._page) as world:
                shown: list[float] = await world.evaluate(_SHOWN)
                return shown
        except (Error, TimeoutError):
            return None
