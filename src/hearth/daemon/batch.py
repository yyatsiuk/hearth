"""Batch reads own an indexed output directory and retain individual page errors."""

import asyncio
import uuid
from pathlib import Path

from hearth.config import Settings
from hearth.crawl import page_filename
from hearth.daemon.documents import save_page, scrape_page
from hearth.daemon.schemas import BatchRequest
from hearth.models import CrawlPage, CrawlResult, Document
from hearth.output import allowed_roots, claim_directory, resolve_output, write_index
from hearth.ports import ScrapeEngine
from hearth.request_context import request_scope


async def batch_scrape(
    engine: ScrapeEngine, request: BatchRequest, settings: Settings
) -> tuple[Document, ...]:
    roots = allowed_roots(request.cwd, settings)
    directory = (
        resolve_output(Path(request.cwd) / request.out_dir, roots) if request.out_dir else None
    )
    index = CrawlResult(
        job_id=uuid.uuid4().hex, root=request.urls[0], done=False, out_dir=str(directory or "")
    )
    if directory:
        await asyncio.to_thread(claim_directory, index, roots, overwrite=request.overwrite)
    with request_scope("batch"):
        documents = await asyncio.gather(
            *(scrape_page(engine, url, request.options) for url in request.urls)
        )
    if directory is None:
        return tuple(documents)
    saved = tuple(
        await asyncio.gather(
            *(
                asyncio.to_thread(
                    save_page,
                    doc,
                    directory / page_filename(i, doc.url),
                    roots,
                    overwrite=request.overwrite,
                )
                for i, doc in enumerate(documents, 1)
            )
        )
    )
    pages = tuple(
        CrawlPage(
            url=doc.url,
            title=doc.error or doc.title,
            status=doc.status,
            words=doc.stats.words,
            file=Path(doc.saved_path).name if doc.saved_path else None,
            warnings=doc.diagnostics.warnings,
        )
        for doc in saved
    )
    await asyncio.to_thread(
        write_index, index.model_copy(update={"done": True, "pages": pages}), roots, kind="batch"
    )
    return saved
