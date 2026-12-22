"""A browser read that runs out of time, answered with the page's plain HTTP reading.

When Chrome has not finished an eligible page `[http_rescue] after_s` into its read, the
page is asked once over plain HTTP beside it (docs/DESIGN.md 5, HTTP first, Rescue). The
browser keeps all its time; only a plain reading that passed the checks lets it be given up,
shortly before the request's deadline, so that the reply still arrives in time.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from typing import Any, Protocol

from hearth.egress.browser_errors import browser_error_label
from hearth.egress.errors import network_kind
from hearth.models import Document
from hearth.reading.request_budget import current_budget

log = logging.getLogger(__name__)
# Kept back from the request's deadline when a browser read is given up, and the latest a
# rescue's plain response may arrive: what follows the ladder (the copy and fallback checks,
# the cache write, the daemon's reply) must still finish inside the caller's limit.
MARGIN_S = 0.5
# A read with a short limit of its own asks sooner, at this share of its time: host pacing
# alone can take 1.5 s, and the plain answer must be in hand before the browser is given up.
EARLY_SHARE = 0.4
# How soon a batch page that was waiting in line is looked at again.
_QUEUE_CHECK_S = 0.25
SOURCE = "http_rescue"
WARNING = "browser_timeout"


class Plain(Protocol):
    """The rescue's result; only whether it passed the checks is read here."""

    @property
    def document(self) -> Document | None: ...


def start_after(after_s: float, time_left: float) -> float:
    """Seconds into a browser read at which its plain request starts.

    `after_s` for an ordinary read (8 s of 30); sooner when the read has less time, as the
    reads of an `evidence` call have, so that a short limit still ends with a page.
    """
    return min(after_s, max(0.0, time_left) * EARLY_SHARE)


async def read_for(reading: asyncio.Future[Any], seconds: float) -> None:
    """Wait until the browser read is done or has used `seconds` of its own time.

    A batch page's time stops while it waits for its host or a tab (RequestBudget), so it
    cannot run out there and needs no rescue. Counted from the batch's start, every page still
    in line asked over plain HTTP at the eighth second, in the same line: 9 requests beside
    a 13-page batch, which held the site's places and were cut off as they were sent
    (2026-12-22).
    """
    budget = current_budget.get()
    if budget is None or not budget.exclude_queue or budget.wall_deadline is not None:
        await asyncio.wait({reading}, timeout=seconds)  # waiting in line costs this read time
        return
    began = budget.active_s
    while not reading.done() and (left := seconds - (budget.active_s - began)) > 0:
        await asyncio.wait({reading}, timeout=max(left, _QUEUE_CHECK_S))


def timed_out(exc: BaseException) -> bool:
    """Whether a failed browser read ran out of time, as its error document would say.

    The request's own deadline cancels the read and surfaces as an empty TimeoutError;
    Playwright's own limits raise "Timeout 15000ms exceeded."
    """
    if isinstance(exc, TimeoutError):
        return True
    message = str(exc)
    return bool(message) and network_kind(message.splitlines()[0]) == "timeout"


def rescued(document: Document) -> Document:
    """A passing plain reading, labelled as the reply to a browser read that timed out."""
    diagnostics = document.diagnostics.model_copy(
        update={"warnings": (*document.diagnostics.warnings, WARNING)}
    )
    return document.model_copy(
        update={"meta": {**document.meta, "html_source": SOURCE}, "diagnostics": diagnostics}
    )


async def wait_for_browser(
    reading: asyncio.Future[Any],
    rescue: asyncio.Task[Any],
    deadline: Callable[[], float],
) -> None:
    """Wait for the browser read once the plain request has started.

    Returns when the browser read is done, or when a passing plain reading is in hand and
    the request's deadline less MARGIN_S has come; then the caller gives the browser up.
    The deadline is read again after each wait, since a budget can move it.
    """
    await asyncio.wait({reading, rescue}, return_when=asyncio.FIRST_COMPLETED)
    if reading.done():
        return
    plain: Plain = rescue.result()
    if plain.document is None:
        # Nothing to answer with: the browser keeps all of its time, as without a rescue.
        await asyncio.wait({reading})
        return
    loop = asyncio.get_running_loop()
    while not reading.done() and (left := deadline() - MARGIN_S - loop.time()) > 0:
        await asyncio.wait({reading}, timeout=left)


async def cancel_and_join(tasks: Iterable[asyncio.Future[Any] | None]) -> None:
    """Cancel the tasks and wait until they have ended, even if cancelled again meanwhile.

    A browser read cleans up (closes its context) when it is cancelled; that must finish
    before the caller's own cancellation goes on, as it does for a read cancelled in place.
    """
    pending = {task for task in tasks if task is not None}
    for task in pending:
        task.cancel()
    again: asyncio.CancelledError | None = None
    while not all(task.done() for task in pending):
        try:
            await asyncio.wait(pending)
        except asyncio.CancelledError as exc:
            again = exc
    for task in pending:
        # Consumed so asyncio never reports it as unretrieved; the caller has the reason.
        if not task.cancelled():
            task.exception()
    if again is not None:
        raise again


def abandoned(task: asyncio.Future[Any]) -> None:
    """Done callback of work given up mid-way (a browser read, a rescue no longer needed)."""
    if not task.cancelled() and (exc := task.exception()) is not None:
        label = browser_error_label(exc)
        log.warning("HTTP-first rescue: abandoned work failed (%s)", label)
