"""`map`: a site's URLs from its sitemaps and the start page, the asked path's first."""

import asyncio
from collections.abc import Iterable

from hearth.daemon.documents import scrape_page
from hearth.models import MapReport
from hearth.policy import normalize_url
from hearth.ports import ScrapeEngine
from hearth.site_reader import SiteReader, normal_links, same_site
from hearth.sitemaps import discover, scope_of, under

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
        document = await scrape_page(engine, asked)
        root = normalize_url(document.final_url)
        scope = _scope(asked, root)
        found = await discover(reader, root, scope)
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


def _scope(asked: str, final: str) -> str:
    """The asked directory, unless a redirect left it (another host, another version).

    prometheus.io/docs/ redirects to /docs/introduction/overview/; the question is /docs/.
    """
    scope = scope_of(asked)
    return scope if same_site(asked, final) and under(final, scope) else scope_of(final)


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
