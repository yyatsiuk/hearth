"""`map`: a site's URLs from its sitemaps and the start page, the asked path's first."""

import asyncio
from collections.abc import Iterable

from hearth.daemon.documents import scrape_page
from hearth.models import Document, MapReport
from hearth.policy import normalize_url
from hearth.ports import ScrapeEngine
from hearth.site_reader import SiteReader, normal_links, same_site
from hearth.sitemaps import (
    Discovery,
    begin,
    discover,
    finish,
    read_named,
    scope_of,
    start_scope,
    under,
)

__all__ = ["map_report", "map_site"]


async def map_report(
    engine: ScrapeEngine,
    url: str,
    search: str | None = None,
    limit: int = 500,
    *,
    reader: SiteReader | None = None,
) -> MapReport:
    if not 1 <= limit <= 50_000:
        raise ValueError("map limit must be between 1 and 50000")
    asked = normalize_url(url)
    own_reader = reader is None
    reader = reader or SiteReader()
    try:
        document, found = await _read_beside(engine, reader, asked)
        root = normalize_url(document.final_url)
        scope = start_scope(asked, root)
        links = await asyncio.to_thread(normal_links, root, document.links)
    finally:
        if own_reader:
            await reader.close()
    merged = (
        url
        for url in dict.fromkeys((*found.urls, *links))
        if search is None or search.casefold() in url.casefold()
    )
    inside, outside = _partition(merged, scope)
    return MapReport(
        urls=(*inside, *outside)[:limit],
        total=len(inside) + len(outside),
        scope=scope,
        in_scope=len(inside),
        notes=found.notes,
    )


async def _read_beside(
    engine: ScrapeEngine, reader: SiteReader, asked: str
) -> tuple[Document, Discovery]:
    """The start page and the site's sitemaps, read at the same time.

    Discovery's first step (robots.txt and the site's own sitemaps) needs only the site and
    the asked directory, so it starts beside the page read; host admission still spaces and
    caps every request. When the page lands on another site or outside the asked directory,
    that work is dropped and discovery starts again from where it landed.
    """
    run = begin(reader, asked, scope_of(asked))
    early = asyncio.create_task(read_named(run))
    try:
        document = await scrape_page(engine, asked)
        root = normalize_url(document.final_url)
        scope = start_scope(asked, root)
        if same_site(asked, root) and scope == run.scope:
            await early
            return document, await finish(run, root)
        await _drop(early)
        return document, await discover(reader, root, scope)
    finally:
        await _drop(early)


async def _drop(task: "asyncio.Task[None]") -> None:
    if not task.done():
        task.cancel()
    # gather, unlike awaiting the task, still raises when this caller is the one cancelled.
    await asyncio.gather(task, return_exceptions=True)


def _partition(urls: Iterable[str], scope: str) -> tuple[list[str], list[str]]:
    # The asked path's pages first: MDN's English sitemap starts with pages outside /docs/.
    inside: list[str] = []
    outside: list[str] = []
    for url in urls:
        (inside if under(url, scope) else outside).append(url)
    return inside, outside


async def map_site(
    engine: ScrapeEngine,
    url: str,
    search: str | None = None,
    limit: int = 500,
    *,
    reader: SiteReader | None = None,
) -> tuple[str, ...]:
    return (await map_report(engine, url, search, limit, reader=reader)).urls
