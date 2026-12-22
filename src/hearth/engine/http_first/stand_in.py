"""A page of an `evidence` call: its glance render, or its plain reading standing in.

docs/DESIGN.md section 10, Evidence for a question. The page is asked over plain HTTP at
once, with the rescue's request, checks and extraction. Its glance render waits
(`held_back`): a plain reading that passes first is the page's reading and Chrome is not
started. Once started, the render is the page's reading when it is back within the call's
preference window. After it, a plain reading that passed the checks answers for a page still
rendering (`StandIn.needed`). A page with neither keeps rendering until the call's deadline.
Nothing of the page's read runs on after it returns: the losing reading is cancelled.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from hearth.models import Document
from hearth.request_context import StandIn

SOURCE = "http_stand_in"


class Plain(Protocol):
    """The plain request's result; only its passing document is read here."""

    @property
    def document(self) -> Document | None: ...


def stood_in(document: Document) -> Document:
    """A passing plain reading, labelled as answering for a render that was not back."""
    return document.model_copy(update={"meta": {**document.meta, "html_source": SOURCE}})


def holds_less(document: Document) -> bool:
    """Whether a glance's reading (deep search, evidence) can hold less than the page.

    A glance render (no scroll pass, short settle) and a plain reading standing in for one
    can; such a reading is never written to the page cache, so `scrape` reads the page.
    What a glance reads without rendering (a file, a site API, a trusted host's plain HTTP
    reading) is the same reading a scrape would get, unless the glance's deadline cut
    optional work short (`RequestBudget.lost_optional`, checked by the router).
    """
    if document.meta.get("html_source") == SOURCE:
        return True
    return document.content_type == "html" and document.tier in {"browser", "browser_recovery"}


async def held_back[P: Plain](
    plain: asyncio.Task[P], sent: asyncio.Event, after_s: float
) -> P | None:
    """The wait before Chrome starts: until the plain request ends, or `after_s` after the
    host's queue let it go (`sent`).

    Returns a passing plain reading: the page is read and needs no render. None: start Chrome.
    """
    leaving = asyncio.ensure_future(sent.wait())
    try:
        await asyncio.wait({plain, leaving}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        leaving.cancel()
    await asyncio.wait({plain}, timeout=after_s)
    if plain.done() and (answer := plain.result()).document is not None:
        return answer
    return None


async def race[P: Plain](
    reading: asyncio.Future[Any], plain: asyncio.Task[P], slot: StandIn
) -> P | None:
    """None once the render is back; a passing plain reading once it may stand in first.

    A passing plain reading is offered to the call as soon as it arrives, so the call can
    tell when every page has a reading in hand.
    """
    needed = asyncio.ensure_future(slot.needed())
    offered: P | None = None
    waiting: set[asyncio.Future[Any]] = {reading, plain, needed}
    try:
        while not reading.done():
            if offered is not None and needed.done():
                return offered
            done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            waiting -= done
            if plain in done:
                if (answer := plain.result()).document is not None:
                    offered = answer
                    slot.offer(answer.document.final_url)
                else:
                    slot.declined()
        return None
    finally:
        needed.cancel()
