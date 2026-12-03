"""Read one job page anonymously, once, through the car offers read pool.

Most sources are read the way housing pages are (`homes.reader.read_page`): one original
public attempt whose page may send only GET requests. The USAJOBS search page loads its
results with its own POST (htmx) after the page opens, so read that way it showed the search
form and no results (684 characters, no cards, 2026-11-26) while an ordinary read of the same
address showed 25 cards. That page alone is read as an ordinary scrape: live only, fresh, no
paid fallback, no browser recovery. A posting's own page, read for its pay, may follow a
redirect between a host and its www. name and nowhere else.

An employer's board feed may be up to 24 MB, not 5. Measured 2026-11-26 through this reader:
one large employer's Ashby feed of several hundred postings was 15,341,410 bytes in 3.2 s with
`includeCompensation=true` and 14,646,220 bytes in 2.8 s without it, so neither fits 5 MB and
compensation costs 5% more; 24 MB leaves half again that board's size. The feed is parsed in
a worker thread (`service._Run.one`), off the event loop.
"""

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from typing import cast
from urllib.parse import urlsplit

from hearth.daemon.offer_reads import PublicReads
from hearth.engine.router import ScrapeResult
from hearth.engine.snapshot.model import PageSnapshot
from hearth.engine.urls import clean_url
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.cars.source_reads import wall_status
from hearth.offers.homes import reader as homes_reader
from hearth.ports import ScrapeEngine
from hearth.request_context import (
    glance,
    larger_feed,
    live_only,
    original_public,
    request_scope,
)

_OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)
_PAGE_POSTS = frozenset(("usajobs",))
_FEEDS = frozenset(("greenhouse", "ashby", "lever", "smartrecruiters"))
_FEED_CAP = 24 * 1024 * 1024
# Databricks' posting addresses (databricks.com/...?gh_jid=) move to www.databricks.com, which
# the housing reader's same-host rule refused: "Redirect left the supported original public
# page" on all 6 of 6 reads (2026-11-26).
_POSTING_PAGE = "posting_page"
type Capture = Callable[[str, ScrapeOptions], Awaitable[ScrapeResult | None]]


def same_site(url: str) -> Callable[[str], bool]:
    """A redirect may stay on the host or move between it and its www. name."""
    host = (urlsplit(url).hostname or "").removeprefix("www.")

    def allowed(destination: str) -> bool:
        parts = urlsplit(clean_url(destination) or "")
        return parts.scheme == "https" and (parts.hostname or "").removeprefix("www.") == host

    return allowed


async def _capture(
    engine: ScrapeEngine, target: ReadTarget
) -> tuple[Document, PageSnapshot | None]:
    capture = getattr(engine, "inventory_artifact", None) or getattr(
        engine, "scrape_with_artifact", None
    )
    # The USAJOBS search page is an ordinary read; a posting page an original public one, read
    # as a glance (no scroll pass): only its words once still are needed.
    if target.source in _PAGE_POSTS:
        scope: AbstractContextManager[None] = live_only()
        look: AbstractContextManager[None] = nullcontext()
    else:
        scope, look = original_public(same_site(target.url)), glance()
    with request_scope("scrape"), scope, look:
        result = await cast(Capture, capture)(target.url, _OPTIONS) if capture else None
        if result is None:
            return await engine.scrape(target.url, _OPTIONS), None
    return result.document, result.snapshot


async def read_page(
    engine: ScrapeEngine, pool: PublicReads, target: ReadTarget
) -> tuple[Document, PageSnapshot | None]:
    """The page and its snapshot; a wall gives no snapshot, so nothing behind it is read."""
    if target.source in _FEEDS:
        with larger_feed(_FEED_CAP):
            return await homes_reader.read_page(engine, pool, target)
    if target.source not in _PAGE_POSTS and target.source != _POSTING_PAGE:
        return await homes_reader.read_page(engine, pool, target)
    kept: dict[str, PageSnapshot | None] = {}

    async def operation() -> Document:
        doc, snapshot = await _capture(engine, target)
        kept["snapshot"] = snapshot
        return doc

    host = (urlsplit(target.url).hostname or "").removeprefix("www.")
    doc = await pool.fetch(target.url, host, target.source, operation)
    return doc, None if wall_status(doc) else kept.get("snapshot")
