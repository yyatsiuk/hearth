"""Read one housing search page anonymously, once, keeping its snapshot for the parsers.

Reads go through the car offers read pool (`daemon/offer_reads.PublicReads`): two at a time,
two per host, spaced, and a refusal is remembered for ten minutes across calls.
"""

from collections.abc import Awaitable, Callable
from typing import cast
from urllib.parse import urlsplit

from hearth.daemon.offer_reads import PublicReads
from hearth.engine.router import ScrapeResult
from hearth.engine.snapshot.model import PageSnapshot
from hearth.engine.urls import clean_url
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.cars.source_reads import wall_status
from hearth.ports import ScrapeEngine
from hearth.request_context import original_public, request_scope

# The car reader's options: one fresh anonymous attempt, no paid fallback, no recovery.
_OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)

type Capture = Callable[[str, ScrapeOptions], Awaitable[ScrapeResult | None]]


def _same_site(target: ReadTarget) -> Callable[[str], bool]:
    host = urlsplit(target.url).hostname

    def allowed(url: str) -> bool:
        clean = clean_url(url)
        parts = urlsplit(clean or "")
        return bool(clean) and parts.scheme == "https" and parts.hostname == host

    return allowed


async def _capture(
    engine: ScrapeEngine, target: ReadTarget
) -> tuple[Document, PageSnapshot | None]:
    capture = getattr(engine, "inventory_artifact", None) or getattr(
        engine, "scrape_with_artifact", None
    )
    with request_scope("scrape"), original_public(_same_site(target)):
        result = await cast(Capture, capture)(target.url, _OPTIONS) if capture else None
        if result is None:
            return await engine.scrape(target.url, _OPTIONS), None
    return result.document, result.snapshot


async def read_page(
    engine: ScrapeEngine, pool: PublicReads, target: ReadTarget
) -> tuple[Document, PageSnapshot | None]:
    """The page and its snapshot; a wall gives no snapshot, so nothing behind it is read."""
    kept: dict[str, PageSnapshot | None] = {}

    async def operation() -> Document:
        doc, snapshot = await _capture(engine, target)
        kept["snapshot"] = snapshot
        return doc

    host = (urlsplit(target.url).hostname or "").removeprefix("www.")
    doc = await pool.fetch(target.url, host, target.source, operation)
    snapshot = kept.get("snapshot")
    return doc, None if wall_status(doc) else snapshot
