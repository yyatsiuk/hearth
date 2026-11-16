"""Bounded page workers and deterministic crawl output."""

import asyncio
import re
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.daemon.documents import save_page, scrape_page
from hearth.models import CrawlPage, CrawlResult, Document
from hearth.output import write_index
from hearth.ports import ScrapeEngine

if TYPE_CHECKING:
    from hearth.crawl import CrawlContext


def page_filename(index: int, url: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", urlsplit(url).path.strip("/")).strip("-")[:80]
    return f"{index:03d}-{slug or 'index'}.md"


def route_failure(documents: Sequence[Document]) -> Document | None:
    return next(
        (doc for doc in documents if doc.block and doc.block.kind == "egress_unavailable"), None
    )


async def fetch_frontier(
    engine: ScrapeEngine, urls: Sequence[str], workers: int
) -> AsyncGenerator[tuple[int, Document]]:
    """Reserve discovery indices before fetching; cancel and join every owned worker."""
    pending: dict[asyncio.Task[Document], int] = {}
    cursor = 0
    try:
        while cursor < len(urls) or pending:
            while cursor < len(urls) and len(pending) < workers:
                pending[asyncio.create_task(scrape_page(engine, urls[cursor]))] = cursor
                cursor += 1
            done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in sorted(done, key=pending.__getitem__):
                index = pending.pop(task)
                yield index, task.result()
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def store_page(
    document: Document,
    url: str,
    index: int,
    result: CrawlResult,
    roots: Sequence[Path],
    *,
    overwrite: bool,
) -> CrawlPage:
    saved = await asyncio.to_thread(
        save_page,
        document,
        Path(result.out_dir) / page_filename(index, url),
        roots,
        overwrite=overwrite,
    )
    return CrawlPage(
        url=url,
        title=saved.error or saved.title,
        status=saved.status,
        words=saved.stats.words,
        file=Path(saved.saved_path).name if saved.saved_path else None,
        warnings=saved.diagnostics.warnings,
    )


async def publish_index(
    result: CrawlResult,
    roots: Sequence[Path],
    progress: Callable[[CrawlResult], None] | None,
) -> None:
    await asyncio.to_thread(write_index, result, roots)
    if progress:
        progress(result)


async def walk_level(
    engine: ScrapeEngine,
    initial: CrawlResult,
    frontier: Sequence[str],
    context: "CrawlContext",
    roots: Sequence[Path],
) -> tuple[CrawlResult, tuple[Document, ...]]:
    pages: dict[int, CrawlPage] = {}
    documents: dict[int, Document] = {}
    result = initial
    async with aclosing(fetch_frontier(engine, frontier, context.workers)) as completions:
        async for index, document in completions:
            documents[index] = document
            pages[index] = await store_page(
                document,
                frontier[index],
                len(initial.pages) + index + 1,
                initial,
                roots,
                overwrite=context.overwrite,
            )
            result = initial.model_copy(
                update={
                    "pages": (*initial.pages, *(pages[key] for key in sorted(pages))),
                    "queued": len(frontier) - len(pages),
                    "failure": initial.failure
                    or route_failure(tuple(documents[key] for key in sorted(documents))),
                }
            )
            await publish_index(result, roots, context.progress)
    # Expand in discovery order only; network timing must not choose the next BFS level.
    return result, tuple(documents[index] for index in sorted(documents))
