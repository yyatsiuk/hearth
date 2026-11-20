"""`map`: a site's URLs from its sitemaps and the start page, the asked path's first."""

import asyncio
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from hearth.daemon.documents import scrape_page
from hearth.models import Document, MapReport
from hearth.policy import PolicyGate, normalize_url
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

# How often the page read is checked for its first request; a page takes seconds.
STARTED_POLL_S = 0.05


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
    the asked directory, so it starts beside the page read, once the page's own first
    request to the host has started: host admission spaces requests to a host about a
    second apart, and the page must not wait behind robots.txt. A page answered without a
    request to the host (from the cache, or a site API) is simply read first. When the page
    lands on another site or outside the asked directory, the early work is dropped and
    discovery starts again from where it landed.
    """
    page = asyncio.create_task(scrape_page(engine, asked))
    early: asyncio.Task[None] | None = None
    try:
        run = begin(reader, asked, scope_of(asked))
        if await _page_started(page, reader, asked):
            early = asyncio.create_task(read_named(run, early=True))
        document = await page
        root = normalize_url(document.final_url)
        scope = start_scope(asked, root)
        if early and same_site(asked, root) and scope == run.scope:
            await early
            if not run.abandoned:
                return document, await finish(run, root)
        return document, await discover(reader, root, scope)
    finally:
        for task in (page, early):
            if task is not None:
                await _drop(task)


async def _page_started(page: "asyncio.Task[Document]", reader: SiteReader, asked: str) -> bool:
    """True once a request to the asked host has started; False if the page ended first."""
    gate, host = reader.gate, urlsplit(asked).hostname or ""
    if not isinstance(gate, PolicyGate):
        return not page.done()
    before = gate.starts(host)
    while not page.done():
        if gate.starts(host) > before:
            return True
        await asyncio.sleep(STARTED_POLL_S)
    return False


async def _drop(task: "asyncio.Task[Any]") -> None:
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
