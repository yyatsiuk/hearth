"""Read a search's first results so they can be ordered by what the pages say.

The reads go through the same engine as any scrape: the cache first, then the usual
ladder under host policy and pacing, with the paid fallback refused. All of them share
one deadline; a page that is not back by then is simply not read.
"""

import asyncio
import logging
from collections.abc import Sequence

from hearth.models import Document, ScrapeOptions
from hearth.ports import ScrapeEngine
from hearth.search.features import PAGE_CHARS, READABLE_WORDS, PageText

logger = logging.getLogger(__name__)
# Failures that say more about the moment than about the page: a rate limit, a timeout.
_PASSING_BLOCKS = frozenset({"http_429", "rate_limited"})


async def read_pages(
    engine: ScrapeEngine, urls: Sequence[str], timeout_s: float
) -> dict[str, Document]:
    """The documents that came back within `timeout_s`, by URL."""
    options = ScrapeOptions(timeout_s=timeout_s, fallback=False)
    tasks = {url: asyncio.create_task(engine.scrape(url, options)) for url in urls}
    if not tasks:
        return {}
    try:
        # The engine enforces the same deadline itself; the margin lets it report a timeout.
        await asyncio.wait(tasks.values(), timeout=timeout_s + 1.0)
    finally:
        for task in tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
    documents = {}
    for url, task in tasks.items():
        if task.cancelled():
            continue
        failure = task.exception()
        if failure is None:
            documents[url] = task.result()
        else:
            logger.warning(
                {
                    "operation": "search",
                    "event": "deep_read_failed",
                    "reason": type(failure).__name__,
                }
            )
    return documents


def page_text(document: Document) -> PageText | None:
    """What the ranker may conclude from one read, or None when the read says nothing.

    A timeout or a rate limit is not evidence that the page is unreadable, so the result
    stays unread. Any other failure means an agent following the link gets nothing.
    """
    kind = document.block.kind if document.block else None
    if document.status == "blocked" and kind in _PASSING_BLOCKS:
        return None
    error = document.error or ""
    # A site API that is out of quota or slow fails the same way for every page it serves.
    if document.status == "error" and (
        kind == "timeout" or "timeout" in error.lower() or error.startswith("Adapter ")
    ):
        return None
    if document.status != "ok" or document.stats.words < READABLE_WORDS:
        return PageText(readable=False)
    return PageText(
        readable=True,
        title=document.title or "",
        text=document.markdown[:PAGE_CHARS],
        words=document.stats.words,
    )
