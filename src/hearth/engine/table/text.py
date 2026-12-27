"""Rows from a CSV or workbook another reader downloaded within its ordinary size cap.

A CSV served at an address without a .csv name (an SDMX API's format=csvfilewithlabels) is
read by the direct, HTTP or browser reader within the inline cap. A query then selects its
rows with the same scan a .csv download gets, instead of picking text passages.
"""

import asyncio
from contextlib import AsyncExitStack, nullcontext

from hearth.cache.store import SQLiteCache
from hearth.config import hearth_home
from hearth.config.private_files import private_directory
from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import stats
from hearth.engine.table import read as table_read
from hearth.engine.table.delimited import Declared
from hearth.models import Document, ScrapeOptions
from hearth.ports import DocumentCache, Gatekeeper
from hearth.reading.focus import Export, Focus, current_focus, table_export, table_url
from hearth.reading.request_budget import current_budget
from hearth.worker_process import scratch_directory


def has_rows(document: Document) -> bool:
    """Rows a question can look up. The lookup writes them to a scratch file, so never those of
    a file from the person's own Chrome, whose text is searched instead."""
    return (
        document.ok
        and document.tier != "connected_browser"
        and document.meta.get("delimited") == "true"
        and document.meta.get("focused_read") != "true"
    )


def reusable_workbook(raw: RawResource) -> bool:
    # We recheck the requested and final URLs before serving rows from the cache. A longer
    # or unknown chain needs a fresh download through its intermediate host admissions.
    directives = {
        part.partition("=")[0].strip().lower()
        for part in raw.headers.get("cache-control", "").split(",")
    }
    varies = {part.strip().lower() for part in raw.headers.get("vary", "").split(",")}
    return raw.redirect_count in (0, 1) and not (
        directives & {"private", "no-store", "no-cache"}
        or varies & {"*", "cookie", "authorization"}
    )


async def cached_workbook(
    cache: DocumentCache, gate: Gatekeeper, url: str, options: ScrapeOptions, doc: Document | None
) -> tuple[Document | None, bytes | None]:
    """A saved workbook overview needs its original bytes for a query or a save."""
    if (
        doc is None
        or not doc.ok
        or doc.content_type != "office"
        or table_url(url)  # named data files go through TableStore, including its hop checks
        or not (current_focus.get() or table_export.get())
    ):
        return doc, None
    if not doc.meta.get("workbook"):
        # Older workbook previews had no format marker or retained bytes.
        return (None if doc.markdown.startswith("## Sheet: ") else doc), None
    if doc.final_url != url:
        final = await gate.allows(doc.final_url)
        if not final.allowed:
            raise PermissionError(final.reason or "Cached workbook denied by policy")
    source = await cache.input_for(url, options, doc) if isinstance(cache, SQLiteCache) else None
    return (doc, source[0]) if source is not None else (None, None)


async def downloaded_rows(
    document: Document,
    focus: Focus | None,
    deadline: float,
    slots: asyncio.Semaphore,
    *,
    workbook: bytes | None = None,
    export: Export | None = None,
) -> Document:
    root = hearth_home() / "run" / "tables"
    private_directory(root)
    budget = current_budget.get()
    meta = {**document.meta, "focused_read": "true", "table_lookup": "true"}
    async with AsyncExitStack() as stack:
        with budget.reader_queue() if budget else nullcontext():
            await stack.enter_async_context(slots)
        if budget and budget.wall_deadline is not None:
            deadline = budget.deadline
        if focus is not None and focus.deadline is not None:
            deadline = min(deadline, focus.deadline)
        path = stack.enter_context(scratch_directory(root)) / "input"
        if workbook is not None:
            await asyncio.to_thread(path.write_bytes, workbook)
        else:
            await asyncio.to_thread(path.write_text, document.markdown, encoding="utf-8")
        declared = Declared.of(document.meta)
        if export is not None:
            result, target = await table_read.export_rows_to_file(
                path, "utf-8", export, deadline, declared
            )
            meta.update(table_export=str(target), saved_summary=result)
        else:
            assert focus is not None
            result = await table_read._worker(
                path, focus, "utf-8", deadline, can_export=workbook is not None, declared=declared
            )
    return document.model_copy(update={"markdown": result, "stats": stats(result), "meta": meta})
