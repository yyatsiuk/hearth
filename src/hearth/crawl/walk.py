"""Bounded page workers and deterministic crawl output."""

import asyncio
import hashlib
import re
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import aclosing
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.models import CrawlPage, CrawlResult, Document
from hearth.output.render import write_index
from hearth.ports import ScrapeEngine
from hearth.reading.pages import save_page, scrape_page
from hearth.text.file_names import fit
from hearth.text.urls import normalize_url

if TYPE_CHECKING:
    from hearth.crawl.run import CrawlContext

# Pages below this are warned thin (engine/document/assemble.py); short bodies such as a bare
# "Redirecting" page may legitimately repeat, and repeating them costs little.
SAME_TEXT_MIN_WORDS = 50
_LINK_TARGET = re.compile(r"\]\([^)]*\)")
_BARE_URL = re.compile(r"https?://\S+")


def page_filename(index: int, url: str, folder: Path | None = None) -> str:
    """`NNN-<path words>.md`; with `folder`, Windows cuts the name to keep the path in its limit."""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", urlsplit(url).path.strip("/")).strip("-")[:80]
    prefix = f"{index:03d}-"
    slug = slug or "index"
    if folder is not None:
        slug = fit(slug, folder, len(prefix) + len(".md"))
    return f"{prefix}{slug}.md"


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


def read_address(document: Document, url: str) -> str:
    """Where a read page came from: the address its redirects ended at, else the one asked for.

    A page that failed keeps the address the crawl asked for; its final address can be a
    login or error page.
    """
    if not document.ok or not document.final_url:
        return url
    try:
        return normalize_url(document.final_url, keep_route=True)
    except ValueError:
        return url


async def store_page(
    document: Document,
    url: str,
    index: int,
    result: CrawlResult,
    roots: Sequence[Path],
    *,
    overwrite: bool,
) -> CrawlPage:
    address = read_address(document, url)
    saved = await asyncio.to_thread(
        save_page,
        document,
        Path(result.out_dir) / page_filename(index, address, Path(result.out_dir)),
        roots,
        overwrite=overwrite,
    )
    return CrawlPage(
        url=address,
        requested=url if address != url else None,
        title=saved.error or saved.title,
        status=saved.status,
        words=saved.stats.words,
        file=Path(saved.saved_path).name if saved.saved_path else None,
        warnings=saved.diagnostics.warnings,
    )


def text_key(document: Document) -> str | None:
    """The page's words without link targets: one page served at two URLs, such as
    prometheus.io's `/docs/prometheus/latest/` and `/docs/prometheus/3.16/`, whose links
    point into their own version."""
    if not document.ok or not document.markdown:
        return None
    words = _BARE_URL.sub(" ", _LINK_TARGET.sub("]", document.markdown)).split()
    if len(words) < SAME_TEXT_MIN_WORDS:
        return None
    return hashlib.sha256(" ".join(words).encode()).hexdigest()


async def store_unique(
    document: Document,
    url: str,
    index: int,
    result: CrawlResult,
    roots: Sequence[Path],
    written: Mapping[str, str],
    *,
    overwrite: bool,
) -> tuple[CrawlPage, dict[str, str], bool]:
    """Write the page unless a page already written has the same text. Returns the page,
    the new text-to-file map and whether the page repeated one already written."""
    key = text_key(document)
    if key is not None and key in written:
        address = read_address(document, url)
        page = CrawlPage(
            url=address,
            requested=url if address != url else None,
            status=document.status,
            title=document.title,
            words=document.stats.words,
            warnings=(f"same text as {written[key]}; not written again",),
        )
        return page, dict(written), True
    page = await store_page(document, url, index, result, roots, overwrite=overwrite)
    if key is not None and page.file:
        return page, {**written, key: page.file}, False
    return page, dict(written), False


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
    written: Mapping[str, str],
) -> tuple[CrawlResult, tuple[Document, ...], dict[str, str]]:
    """Fetch one BFS level. Pages are written in discovery order, so which of two pages with
    the same text is written never depends on network timing; a repeat's links are not
    followed (they lead into the same copy)."""
    pages: list[CrawlPage] = []
    documents: dict[int, Document] = {}
    expand: list[Document] = []
    texts = dict(written)
    listed = frozenset(page.url for page in initial.pages)
    position = 0  # frontier addresses stored or skipped; the next one waits for its read
    result = initial
    async with aclosing(fetch_frontier(engine, frontier, context.workers)) as completions:
        async for index, document in completions:
            documents[index] = document
            while position in documents:
                current, asked = documents[position], frontier[position]
                position += 1
                # A second address for a page already listed adds nothing; its links were followed.
                if current.ok and read_address(current, asked) in listed:
                    continue
                page, texts, repeated = await store_unique(
                    current,
                    asked,
                    len(initial.pages) + len(pages) + 1,
                    initial,
                    roots,
                    texts,
                    overwrite=context.overwrite,
                )
                listed |= {page.url}
                pages.append(page)
                expand.append(_leaf(current) if repeated else current)
            result = initial.model_copy(
                update={
                    "pages": (*initial.pages, *pages),
                    "queued": len(frontier) - position,
                    "failure": initial.failure
                    or route_failure(tuple(documents[key] for key in sorted(documents))),
                }
            )
            await publish_index(result, roots, context.progress)
    # Expand in discovery order only; network timing must not choose the next BFS level.
    return result, tuple(expand), texts


def _leaf(document: Document) -> Document:
    return document.model_copy(update={"links": ()})
