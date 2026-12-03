"""`map`: a site's URLs from its sitemaps and the start page, the asked path's first."""

import asyncio
from collections.abc import Iterable
from contextvars import copy_context

from hearth.crawl.site_reader import SiteReader, normal_links
from hearth.crawl.sitemaps import (
    Discovery,
    begin,
    discover,
    finish,
    read_named,
    start_scope,
    under,
)
from hearth.daemon.documents import scrape_page
from hearth.models import Document, MapReport
from hearth.policy.gate import normalize_url
from hearth.ports import ScrapeEngine
from hearth.request_context import map_landing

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
    reader = reader or SiteReader(gate=getattr(engine, "gate", None))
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
    """Run discovery beside settling once the browser has followed the page redirects."""
    early: asyncio.Task[Discovery | None] | None = None
    landed = ""
    active = True
    # Discovery has its own deadline and routing. Do not inherit the page's RequestBudget.
    discovery_context = copy_context()

    def start(url: str, destination: str) -> None:
        nonlocal early, landed
        if active and early is None and normalize_url(url) == asked:
            landed = normalize_url(destination)
            early = asyncio.create_task(
                _early_discovery(reader, asked, landed), context=discovery_context
            )

    token = map_landing.set(start)
    try:
        document = await scrape_page(engine, asked)
        root = normalize_url(document.final_url)
        if early is not None and root == landed and (found := await early) is not None:
            return document, found
    finally:
        active = False  # A background HTTP comparison can outlive the page task.
        map_landing.reset(token)
        if early is not None:
            early.cancel()
            await asyncio.gather(early, return_exceptions=True)
    return document, await discover(reader, root, start_scope(asked, root))


async def _early_discovery(reader: SiteReader, asked: str, landed: str) -> Discovery | None:
    run = begin(reader, landed, start_scope(asked, landed))
    await read_named(run, early=True)
    return None if run.abandoned else await finish(run, landed)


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
