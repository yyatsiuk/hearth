"""Inputs needed for two views of a cached read. They expire and are evicted with its row."""

import sqlite3
import time

from hearth.cache.ocr_pages import UNKEPT
from hearth.models import Document, ScrapeOptions


def ensure_schema(conn: sqlite3.Connection) -> None:
    # The four-column documents table is also written by already running, older clients.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS document_inputs "
        "(key TEXT PRIMARY KEY, created REAL NOT NULL, body BLOB NOT NULL)"
    )
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS forget_input AFTER DELETE ON documents "
        "BEGIN DELETE FROM document_inputs WHERE key=OLD.key; END"
    )


def pdf_view(doc: Document, body: bytes, options: ScrapeOptions, searching: bool) -> Document:
    """Parse the other page range from this download, keeping how the PDF was obtained."""
    from hearth.engine.pdf.reader import read_pdf  # noqa: PLC0415 - only for a different PDF window
    from hearth.raw_resource import RawResource  # noqa: PLC0415
    from hearth.reading.focus import reply_chars  # noqa: PLC0415
    from hearth.reading.request_budget import request_deadline  # noqa: PLC0415

    raw = RawResource(doc.url, doc.final_url, doc.http_status or 200, {}, body, doc.fetched_at)
    parsed = read_pdf(
        raw,
        first_page=options.first_page,
        deadline=request_deadline(time.monotonic() + options.budget_s),
        searching=searching,
        shown=reply_chars.get(),
        keep=UNKEPT not in doc.meta,
    )
    warnings = tuple(w for w in doc.diagnostics.warnings if not w.startswith("pdf_"))
    return parsed.model_copy(
        update={
            "tier": doc.tier,
            "meta": {k: v for k, v in doc.meta.items() if not k.startswith("pdf_")} | parsed.meta,
            "diagnostics": doc.diagnostics.model_copy(
                update={"warnings": (*warnings, *parsed.diagnostics.warnings)}
            ),
        }
    )
