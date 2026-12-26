"""What a reading leaves behind: what the disk cache may keep, and what is held open instead."""

from hearth.engine.extract.page_completeness import AWAITING_DATA
from hearth.engine.result import ScrapeResult
from hearth.engine.table.text import reusable_workbook
from hearth.models import Document
from hearth.raw_resource import cache_directives
from hearth.reading.focus import PDF_SEARCH, table_url

# Public reads: Chrome and plain HTTP. Never a signed-in, recovered or paid reading.
_OPEN_TIERS = frozenset({"browser", "direct", "browser_http"})


def view_input(result: ScrapeResult, doc: Document) -> bytes | None:
    """The bytes a cached reading keeps beside it, for another view of the same download."""
    if not doc.ok or doc.tier in {"fallback", "connected_browser"} or result.replaced is not None:
        return None
    if result.raw and result.raw.missing:
        return None  # Its rest is asked for by the next read (engine/direct/unfinished.py).
    # A workbook delivered by a page route needs its bytes for later row queries and saves.
    # Named data files already keep a separately admitted source in TableStore.
    if (
        result.raw
        and doc.meta.get("workbook") == "xlsx"
        and not table_url(doc.url)
        and reusable_workbook(result.raw)
    ):
        return result.raw.body
    if result.adapter and doc.meta.get("native_record"):
        return result.adapter.native_body
    if (
        doc.content_type == "pdf"
        and result.raw
        and (
            doc.meta.get(PDF_SEARCH) == "true"
            or (doc.meta.get("pdf_last_page") != doc.meta.get("pdf_pages"))
        )
    ):
        return result.raw.body
    return None


def may_store(result: ScrapeResult, doc: Document) -> bool:
    """Whether the response a reading came from lets a cache keep it (RFC 9111 section 5.2.2.5).

    The page content is what `no-store` protects. A refusal, a 404 and a copy hold none; the
    block is remembered so that the site is not asked again (docs/DESIGN.md section 5).
    """
    if not doc.ok or doc.tier in {"fallback", "connected_browser"} or result.replaced is not None:
        return True
    # A rendered page often has no raw download. Its main response headers live on the
    # snapshot, and the same directive protects the Markdown produced from that snapshot.
    if AWAITING_DATA in doc.diagnostics.warnings:
        return False
    if result.snapshot is not None:
        directives = cache_directives(result.snapshot.headers.get("cache-control", ""))
        if "no-store" in directives:
            return False
    return result.raw is None or result.raw.storable


def may_hold_open(result: ScrapeResult, doc: Document) -> bool:
    """A whole, public reading that only its `no-store` keeps out of the disk cache."""
    return (
        doc.ok
        and doc.tier in _OPEN_TIERS
        and AWAITING_DATA not in doc.diagnostics.warnings
        and not may_store(result, doc)
    )


def open_input(result: ScrapeResult, doc: Document) -> bytes | None:
    """What a follow-up about an open page needs: the cache's bytes, and a workbook's.

    The disk cache keeps no bytes of a `no-store` workbook, so its row queries download it again.
    """
    if result.raw and doc.meta.get("workbook") == "xlsx" and not table_url(doc.url):
        return result.raw.body if result.raw.redirect_count in (0, 1) else None
    return view_input(result, doc)
