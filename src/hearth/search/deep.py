"""Read a search's first results so they can be ordered by what the pages say.

The reads go through the same engine as any scrape: the cache first, then the usual
ladder under host policy and pacing, with the paid fallback refused. All of them share
one deadline; a page that is not back by then is simply not read.
"""

import asyncio
import logging
from collections.abc import Mapping, Sequence

from hearth.models import Document, ScrapeOptions
from hearth.ports import ScrapeEngine
from hearth.request_context import glance, live_only
from hearth.search.features import PAGE_CHARS, READABLE_WORDS, PageText

logger = logging.getLogger(__name__)
# Failures that say more about the moment than about the page: a rate limit, a timeout.
_PASSING_BLOCKS = frozenset({"http_429", "rate_limited"})
# Errors that are about this machine's route to the web, never about the page.
_LOCAL_ERRORS = frozenset({"egress_unavailable"})


async def read_pages(
    engine: ScrapeEngine, urls: Sequence[str], timeout_s: float
) -> dict[str, Document]:
    """The documents that came back within `timeout_s`, by URL."""
    options = ScrapeOptions(timeout_s=timeout_s, fallback=False)
    # A task keeps the context it was created under. Marked live only, these skip the
    # engine's archive and open-copy routes: a copy would send every blocked result of
    # every deep search to the archive, and it is read after the deadline these reads share.
    # They are also glances: ordering needs what a page shows once it is still, and the
    # scroll pass of a full read is most of why ten reads at once missed the deadline.
    with live_only(), glance():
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
        kind == "timeout"
        or kind in _LOCAL_ERRORS
        or "timeout" in error.lower()
        or error.startswith("Adapter ")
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


def page_evidence(
    documents: Mapping[str, Document], asked: int
) -> tuple[dict[str, PageText], tuple[str, ...]]:
    """What the reads of one deep search say, by URL, and a warning when that is little.

    A warning also keeps the response out of the search cache, so the next identical
    search reads again instead of repeating an order that had no page evidence.
    """
    texts = {url: text for url, doc in documents.items() if (text := page_text(doc)) is not None}
    errors = [url for url in texts if documents[url].status == "error"]
    # One page in forty fails with an error. Half of a search's reads failing that way
    # points at this machine (no network, a crashed browser), not at that many dead pages.
    if len(errors) >= 3 and 2 * len(errors) >= len(documents):
        for url in errors:
            del texts[url]
        return texts, (
            f"Deep search: {len(errors)} of {asked} page reads failed with errors and were "
            "not used to order the results; check the network and `hearth doctor`.",
        )
    if 2 * len(texts) < asked:
        return texts, (
            f"Deep search read {len(texts)} of {asked} pages before its deadline; the order "
            "rests mostly on the engines.",
        )
    return texts, ()
