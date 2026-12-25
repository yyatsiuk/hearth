"""A page that never stops loading is read as it stands when its time runs out.

docs/DESIGN.md section 5, Still loading. A navigation that had not reached DOMContentLoaded
by the deadline used to end in an error with nothing, even when the document already showed
its text. Now, a little before the deadline, the page is captured as it is: with readable
main text it is the reply, marked as still loading; without, the error says so in words.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Literal

from playwright.async_api import Error, Page

from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.snapshot.page import PageSnapshot, capture
from hearth.models import Document, ScrapeOptions
from hearth.reading.request_budget import current_budget
from hearth.reading.timing import Download

# Kept back from the read's deadline to capture and extract the page as it stands. A DOM
# snapshot takes 0.01-0.3 s on most pages and extraction under 0.4 s; an ad-heavy page's
# snapshot once took 6.9 s (docs/DESIGN.md section 5, Ad hosts), so the capture is bounded.
# A short read keeps back a share of its time instead: 0.6 s of a 3 s limit.
RESERVE_S = 2.5
RESERVE_SHARE = 0.2
# Kept back from the deadline when the capture itself runs late.
_CAPTURE_MARGIN_S = 0.3
WARNING = INCOMPLETE + "still loading when the time ran out"
type Seen = Literal["no_response", "no_text"]
_SAID: dict[Seen, str] = {
    "no_response": "Read timed out: the site sent no response",
    "no_text": "Read timed out: the page never finished loading and showed no text",
}


class Late(Exception):
    """The navigation had not finished when the deadline less the reserve came."""


class StillLoading(TimeoutError):
    """The read ran out of time; `seen` says what the page showed by then."""

    def __init__(self, seen: Seen) -> None:
        super().__init__(_SAID[seen])
        self.seen: Seen = seen


def still_loading(document: Document) -> bool:
    return WARNING in document.diagnostics.warnings


def reserve_s(budget_s: float) -> float:
    """Seconds kept back from a read's deadline to capture the page as it stands."""
    return min(RESERVE_S, budget_s * RESERVE_SHARE)


async def in_time[T](navigation: Awaitable[T], deadline: Callable[[], float], reserve: float) -> T:
    """The navigation's result, or Late when the deadline less `reserve` comes first.

    The deadline is read again after each wait: a bulk read's budget pauses while queued.
    """
    task = asyncio.ensure_future(navigation)
    loop = asyncio.get_running_loop()
    try:
        while not task.done() and (left := deadline() - reserve - loop.time()) > 0:
            await asyncio.wait({task}, timeout=left)
    except BaseException:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    if task.done():
        return task.result()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    raise Late


async def read_as_it_stands(
    page: Page,
    reader: BrowserFetch,
    url: str,
    options: ScrapeOptions,
    deadline: Callable[[], float],
) -> tuple[Document, PageSnapshot]:
    """The page as it is now, when it shows readable main text; else StillLoading."""
    if reader.failure:
        raise reader.failure
    if reader.response is None:
        raise _seen("no_response")
    status, headers = reader.response
    try:
        async with asyncio.timeout_at(deadline() - _CAPTURE_MARGIN_S):
            snapshot = await capture(page, url)
            snapshot = await asyncio.to_thread(
                replace, snapshot, http_status=status, headers=headers
            )
            document = await asyncio.to_thread(from_snapshot, snapshot, options)
    except (TimeoutError, Error) as exc:
        raise _seen("no_text", reader.downloading) from exc
    warnings = document.diagnostics.warnings
    if not document.ok or "thin_content" in warnings:
        raise _seen("no_text", reader.downloading)
    diagnostics = document.diagnostics.model_copy(update={"warnings": (*warnings, WARNING)})
    return document.model_copy(update={"diagnostics": diagnostics}), snapshot


def _seen(seen: Seen, file: Download | None = None) -> StillLoading:
    # The timeout's next step names what was seen (read_timing.timeout_step).
    if (budget := current_budget.get()) is not None:
        budget.timing.seen = seen
        budget.timing.file = file
    return StillLoading(seen)
