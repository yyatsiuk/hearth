"""Read one job page anonymously, once, through the car offers read pool.

Most sources are read the way housing pages are (`homes.reader.read_page`): one original
public attempt whose page may send only GET requests. The USAJOBS search page loads its
results with its own POST (htmx) after the page opens, so read that way it showed the search
form and no results (684 characters, no cards, 2026-11-26) while an ordinary read of the same
address showed 25 cards. That page alone is read as an ordinary scrape: live only, fresh, no
paid fallback, no browser recovery.
"""

from collections.abc import Awaitable, Callable
from typing import cast
from urllib.parse import urlsplit

from hearth.cars.contracts import ReadTarget
from hearth.cars.source_reads import wall_status
from hearth.daemon.offer_reads import PublicReads
from hearth.engine.router import ScrapeResult
from hearth.engine.snapshot import PageSnapshot
from hearth.homes import reader as homes_reader
from hearth.models import Document, ScrapeOptions
from hearth.ports import ScrapeEngine
from hearth.request_context import live_only, request_scope

_OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)
_PAGE_POSTS = frozenset(("usajobs",))
type Capture = Callable[[str, ScrapeOptions], Awaitable[ScrapeResult | None]]


async def _ordinary(
    engine: ScrapeEngine, target: ReadTarget
) -> tuple[Document, PageSnapshot | None]:
    capture = getattr(engine, "inventory_artifact", None) or getattr(
        engine, "scrape_with_artifact", None
    )
    with request_scope("scrape"), live_only():
        result = await cast(Capture, capture)(target.url, _OPTIONS) if capture else None
        if result is None:
            return await engine.scrape(target.url, _OPTIONS), None
    return result.document, result.snapshot


async def read_page(
    engine: ScrapeEngine, pool: PublicReads, target: ReadTarget
) -> tuple[Document, PageSnapshot | None]:
    """The page and its snapshot; a wall gives no snapshot, so nothing behind it is read."""
    if target.source not in _PAGE_POSTS:
        return await homes_reader.read_page(engine, pool, target)
    kept: dict[str, PageSnapshot | None] = {}

    async def operation() -> Document:
        doc, snapshot = await _ordinary(engine, target)
        kept["snapshot"] = snapshot
        return doc

    host = (urlsplit(target.url).hostname or "").removeprefix("www.")
    doc = await pool.fetch(target.url, host, target.source, operation)
    return doc, None if wall_status(doc) else kept.get("snapshot")
