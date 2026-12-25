"""An answer given before its page has finished loading (docs/DESIGN.md section 5, Early answers).

The daemon opens an `EarlyAnswer` for a `scrape` with a query and runs the read in its own task.
While the page settles, the browser reader asks `stands` whether the passage that would answer is
there and offers the reading of that moment. The reply leaves with it, and the same task reads on:
its finished reading is stored as any read's is, the offered one never.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from hearth.models import Document, ScrapeOptions
from hearth.reading.continuation import READ_WHILE_LOADING

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReadKey:
    """What makes two reads the same read: address, options and network route."""

    url: str
    options: ScrapeOptions
    partition: str


def read_key(url: str, options: ScrapeOptions, partition: str) -> ReadKey:
    """The time limit and `fresh` say how to read a page, not which reading is stored."""
    same = options.model_copy(update={"timeout_s": None, "fresh": False})
    return ReadKey(url, same, partition)


class ReadEnded(asyncio.CancelledError):
    """The reply has left and the page's own read did not finish: nobody waits for more.

    A cancellation, so that no recovery, copy, paid reader or remembered failure follows it.
    """


@dataclass(eq=False, slots=True)
class EarlyAnswer:
    # The passage that answers the question in this document, or None. Runs in a thread.
    stands: Callable[[Document], str | None]
    offered: asyncio.Future[Document]
    key: ReadKey | None = None
    # What the engine adds to every document it returns (its route, its timings).
    dress: Callable[[Document], Document] = field(default=lambda document: document)
    # The reply left with the offered reading.
    replied: bool = False
    # The read holds a tab in Chrome.
    tab: bool = False

    def offer(self, document: Document) -> None:
        if not self.offered.done():
            meta = {**document.meta, READ_WHILE_LOADING: "true"}
            marked = document.model_copy(update={"meta": meta})
            self.offered.set_result(self.dress(marked))


early_answer: ContextVar[EarlyAnswer | None] = ContextVar("hearth_early_answer", default=None)
# Set only around the ladder's own render of the requested page: a comparison, a copy or an
# adapter's request in the same read must not answer for it.
_rendering: ContextVar[EarlyAnswer | None] = ContextVar("hearth_early_rendering", default=None)


def reply_left() -> bool:
    slot = early_answer.get()
    return slot is not None and slot.replied


def rendering() -> EarlyAnswer | None:
    """The answer that this render may still give early."""
    slot = _rendering.get()
    return slot if slot is not None and not slot.offered.done() else None


@contextmanager
def render_of(url: str) -> Iterator[None]:
    slot = early_answer.get()
    mine = slot is not None and slot.key is not None and slot.key.url == url
    token = _rendering.set(slot if mine else None)
    try:
        yield
    finally:
        _rendering.reset(token)


@contextmanager
def holding_tab() -> Iterator[None]:
    slot = _rendering.get()
    if slot is None:
        yield
        return
    slot.tab = True
    try:
        yield
    finally:
        slot.tab = False


async def until_reply[T](work: Awaitable[T], usable: Callable[[T], bool]) -> T:
    """`work`; once the reply has left, a failure or an unusable result ends the read."""
    try:
        result = await work
    except Exception as exc:
        if reply_left():
            log.info("A page failed after its early answer (%s)", type(exc).__name__)
            raise ReadEnded from exc
        raise
    if reply_left() and not usable(result):
        raise ReadEnded
    return result
