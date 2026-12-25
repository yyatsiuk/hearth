"""Ask a page that is still loading whether the passage that answers the question stands.

A watcher beside `settle` looks at the shown text every 0.3 s. Once the text has settled for the
first time it captures and reads the page as for a reply and asks which passage answers. The same
passage in two looks 0.3 s apart is offered as the answer; text that has not changed between them
holds the same passage, so the page is captured again only when it did. Rule and counts:
docs/DESIGN.md section 5, Early answers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING

from playwright.async_api import Response

from hearth.engine.browser.ad_notice import ad_block_notice
from hearth.engine.browser.reader_world import reader_world
from hearth.engine.detect.check_page import CHECK_SELECTOR
from hearth.engine.detect.check_window import behind_check
from hearth.engine.detect.facts import SECURITY_TITLE
from hearth.engine.detect.subscription import shows_preview
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.document.outside_text import with_outside_text
from hearth.engine.snapshot.page import PageSnapshot, capture
from hearth.models import Document
from hearth.output.warning_text import marked_incomplete
from hearth.reading.early_answer import EarlyAnswer, rendering

if TYPE_CHECKING:
    from hearth.engine.browser.page_read import OpenPage

log = logging.getLogger(__name__)
# The rule's own distance between two looks, frozen before it was counted on 171 pages.
_EVERY_S = 0.3
# Until the text has settled once: the pace at which `settle` samples a loading page.
_FIRST_S = 0.1
# A page whose reading takes longer than this is asked once only: it shares the tab and the
# processor with the settling it is meant to shorten.
_SLOW_S = 0.5
# "Shows little text", as `settle` counts it.
_NEARLY_EMPTY = 500
# The check test is `settle`'s, by title and by a check product's markers.
_SHOWN = """() => {
    const text = document.body?.innerText || '';
    let hash = 0;
    for (let i = 0; i < text.length; i++) hash = (hash * 31 + text.charCodeAt(i)) | 0;
    const title = document.title.trim().toLowerCase();
    return {length: text.length, hash,
        check: /just a moment|checking your browser|verifying you are human/i.test(title)
            || new RegExp('^(?:' + __TITLE__ + ')$', 'iu').test(title)
            || (text.length < 3000 && document.querySelector(__CHECK__) !== null)};
}"""
_SHOWN = _SHOWN.replace("__TITLE__", json.dumps(SECURITY_TITLE)).replace(
    "__CHECK__", json.dumps(CHECK_SELECTOR)
)


@dataclass(frozen=True, slots=True)
class _Shown:
    length: int
    hash: int
    check: bool

    @property
    def readable(self) -> bool:
        return not self.check and self.length >= _NEARLY_EMPTY

    def settled_since(self, before: _Shown) -> bool:
        return abs(self.length - before.length) <= max(1, before.length * 0.01)


@dataclass(frozen=True, slots=True)
class _Standing:
    passage: str
    document: Document
    snapshot: PageSnapshot


def _whole(document: Document) -> bool:
    """A reading the ladder would return as it is, without a second look or another reader's help.

    `ok` is the finished page's own verdict: a page that shows only its menus or a placeholder
    is `not_rendered` here too, and waits for its text (late_text.py).
    """
    return (
        document.ok
        and document.content_type == "html"
        and not marked_incomplete(document)
        and not shows_preview(document)
        and ad_block_notice(document) is None
    )


@asynccontextmanager
async def answering_early(
    opened: OpenPage, response: Response | None, *, public: bool
) -> AsyncIterator[None]:
    """Watch the page while the body settles it; not `public`: read with a person's pass."""
    slot = rendering()
    if slot is None or not public or opened.options.wait_for:
        yield
        return
    watcher = asyncio.create_task(_Watch(opened, response, slot).run())
    try:
        yield
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


class _Watch:
    def __init__(self, opened: OpenPage, response: Response | None, slot: EarlyAnswer) -> None:
        self._opened, self._response, self._slot = opened, response, slot

    async def run(self) -> None:
        try:
            if (found := await self._stands()) is not None:
                await self._offer(found)
        except Exception as exc:
            # The page navigated, closed or could not be read yet. The read itself goes on.
            log.debug("No early answer (%s)", type(exc).__name__)

    async def _stands(self) -> _Standing | None:
        """The reading whose passage stood in two looks, or None once asking is given up."""
        async with reader_world(self._opened.page) as world:
            before: _Shown | None = None  # the last look
            read_at: _Shown | None = None  # the look whose text was read
            standing: _Standing | None = None
            settled = slow = False
            while True:
                began = time.monotonic()
                shown = _Shown(**await world.evaluate(_SHOWN))
                if not shown.readable:
                    standing = read_at = None
                elif shown == read_at:
                    if standing is not None:
                        return standing
                elif settled := settled or (before is not None and shown.settled_since(before)):
                    if slow:
                        return None
                    asked = time.monotonic()
                    found = await self._ask()
                    slow = time.monotonic() - asked > _SLOW_S
                    if found and standing and found.passage == standing.passage:
                        return found
                    standing, read_at = found, shown
                before = shown
                every = _EVERY_S if settled else _FIRST_S
                await asyncio.sleep(max(0.0, began + every - time.monotonic()))

    async def _ask(self) -> _Standing | None:
        document, snapshot = await self._read()
        if not _whole(document):
            return None
        passage = await asyncio.to_thread(self._slot.stands, document)
        return _Standing(passage, document, snapshot) if passage else None

    async def _read(self) -> tuple[Document, PageSnapshot]:
        opened, reader = self._opened, self._opened.reader
        snapshot = await capture(opened.page, opened.url, self._response)
        if reader.failure:
            raise reader.failure
        if reader.response:
            snapshot = replace(snapshot, http_status=reader.response[0], headers=reader.response[1])
        document = await asyncio.to_thread(from_snapshot, snapshot, opened.options, page_hooks=True)
        document = await asyncio.to_thread(behind_check, document, snapshot)
        meta = {**document.meta, **reader.ad_block.meta()}
        return document.model_copy(update={"meta": meta}), snapshot

    async def _offer(self, found: _Standing) -> None:
        # The reply's facts from outside the main text; read once, for the reading that is shown.
        document = await asyncio.to_thread(
            with_outside_text,
            found.document,
            self._opened.options,
            partial(from_snapshot, found.snapshot),
        )
        # A page on its way to another document is not the page that was asked for.
        if not self._opened.reader.activity.replacing:
            self._slot.offer(document)
