"""A browser read answered from the page's own first response (docs/DESIGN.md 5, HTTP first).

Chrome opens the page as for any read. When its response names a system that puts the whole text
there (whole_systems.py) and passes the checks of a plain reading, that reading is the reply and
the tab is given up. For every other page Chrome is not held back and reads on as before.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextvars import copy_context
from typing import Any

from hearth.engine.browser.main_response import MainResponse, take_main_response
from hearth.engine.http_first.client import HTML_CAP
from hearth.engine.http_first.rescue import cancel_and_join
from hearth.engine.http_first.whole_systems import declares_whole_page
from hearth.models import Document
from hearth.raw_resource import RawResource

log = logging.getLogger(__name__)
SOURCE = "browser_response"

type Whole = tuple[Document, RawResource]
type Extract = Callable[[RawResource], Awaitable[Document | None]]


async def _first_whole(arrived: asyncio.Queue[MainResponse], extract: Extract) -> Whole | None:
    """The first response of the tab that reads as the whole page; a check page can come before."""
    while True:
        response = await arrived.get()
        raw = response.raw
        if len(raw.body) > HTML_CAP or not await asyncio.to_thread(declares_whole_page, raw.body):
            continue
        try:
            document = await extract(raw)
        except Exception as exc:
            # The browser is reading the page anyway; this only fails to spare it the rest.
            log.warning("First response not read (%s)", type(exc).__name__)
            return None
        if document is not None:
            response.observe(document)
            return labelled(document), raw


def labelled(document: Document) -> Document:
    return document.model_copy(update={"meta": {**document.meta, "html_source": SOURCE}})


async def first_reading[R](
    browser: Callable[[], Awaitable[R]],
    extract: Extract,
    served: Callable[[Document, RawResource | None], R],
    abandon: Callable[[asyncio.Future[Any]], None],
) -> R:
    """`browser()`'s reading, or the one of its first response when that is the whole page."""
    arrived: asyncio.Queue[MainResponse] = asyncio.Queue()

    async def render() -> R:
        take_main_response.set(arrived.put_nowait)
        return await browser()

    outside = copy_context()
    whole = asyncio.create_task(_first_whole(arrived, extract))
    # In this task's context, so that giving up this read ends the render's open steps too
    # (stop_task_steps). The caller runs `first_reading` as a task of its own.
    this = asyncio.current_task()
    assert this is not None
    rendering = asyncio.create_task(render(), context=this.get_context())
    try:
        await asyncio.wait({rendering, whole}, return_when=asyncio.FIRST_COMPLETED)
        if not rendering.done() and (found := whole.result()) is not None:
            # Its tab closes without delaying the reply. Seen from outside the shared context,
            # the step it was in is the render's and ends now.
            outside.run(abandon, rendering)
            return served(*found)
        await asyncio.wait({rendering})
    except BaseException:
        await cancel_and_join((rendering, whole))
        raise
    whole.cancel()
    return rendering.result()
