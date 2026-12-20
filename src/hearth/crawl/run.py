"""Bounded sitemap discovery and breadth-first, robots-aware site crawls."""

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from hearth.config import Settings
from hearth.crawl.robots import RobotsPolicy, parse_robots
from hearth.crawl.site_map import map_site
from hearth.crawl.site_reader import SiteReader, normal_links, same_site
from hearth.crawl.sitemaps import start_scope, under
from hearth.crawl.walk import (
    page_filename,
    publish_index,
    route_failure,
    store_unique,
    walk_level,
)
from hearth.engine.router import Engine
from hearth.models import CrawlOptions, CrawlPage, CrawlResult, Document
from hearth.output.paths import allowed_roots, resolve_output
from hearth.output.render import claim_directory, write_index
from hearth.policy.gate import PolicyGate
from hearth.ports import ScrapeEngine
from hearth.reading.pages import scrape_page
from hearth.request_context import request_scope
from hearth.text.urls import normalize_url

__all__ = [
    "CrawlContext",
    "CrawlScope",
    "SiteReader",
    "crawl_site",
    "map_site",
    "page_filename",
    "same_site",
]

logger = logging.getLogger(__name__)


async def _robots(reader: SiteReader, url: str) -> RobotsPolicy:
    response = await reader.fetch(urljoin(url, "/robots.txt"), url, cross_host_redirects=True)
    if 400 <= response.status < 500:  # RFC 9309 section 2.3.1.3: unavailable permits access.
        return RobotsPolicy()
    if response.status == 200:
        robots = await asyncio.to_thread(
            parse_robots, response.body.decode("utf-8", errors="replace")
        )
        delay = robots.crawl_delay("hearth")
        if delay is not None and isinstance(reader.gate, PolicyGate):
            reader.gate.set_crawl_delay(url, delay)
        return robots
    # Fail closed and preserve the reason in the returned crawl index.
    reason = response.pause or f"robots.txt unavailable (HTTP {response.status}); no pages fetched"
    logger.warning(
        {
            "operation": "diagnostic",
            "event": "robots_unavailable",
            "host": urlsplit(url).hostname,
            "http_status": response.status,
        }
    )
    return RobotsPolicy(error=reason)


@dataclass(frozen=True)
class CrawlScope:
    """The folder a crawl kept to ("" when include globs chose the pages) and how many
    distinct same-site links it saw outside it and did not follow."""

    folder: str
    outside: int = 0


@dataclass(frozen=True)
class CrawlContext:
    reader: SiteReader | None = None
    roots: tuple[Path, ...] | None = None
    progress: Callable[[CrawlResult], None] | None = None
    scope_seen: Callable[[CrawlScope], None] | None = None
    job_id: str = ""
    overwrite: bool = False
    workers: int = 8

    def __post_init__(self) -> None:
        if self.workers < 1:
            raise ValueError("crawl workers must be positive")


def _excluded(url: str, options: CrawlOptions) -> bool:
    path = urlsplit(url).path
    return any(fnmatchcase(path, glob) for glob in options.exclude)


def _in_scope(url: str, root: str, options: CrawlOptions, folder: str) -> bool:
    """Include globs when given; else the start URL's folder (`sitemaps.start_scope`)."""
    if url == root:
        return True
    if options.include:
        path = urlsplit(url).path
        return any(fnmatchcase(path, glob) for glob in options.include)
    return under(url, folder)


async def crawl_site(
    engine: ScrapeEngine,
    url: str,
    out_dir: str | Path,
    options: CrawlOptions | None = None,
    *,
    context: CrawlContext | None = None,
    overwrite: bool = False,
) -> CrawlResult:
    settings = engine.settings if isinstance(engine, Engine) else Settings()
    options = options or CrawlOptions()
    context = context or CrawlContext(workers=settings.crawl.workers)
    root = normalize_url(url, keep_route=True)
    roots = context.roots or allowed_roots(Path.cwd(), settings)
    destination = resolve_output(out_dir, roots)
    reader = context.reader or (
        SiteReader(gate=engine.gate) if isinstance(engine, Engine) else SiteReader()
    )
    result = CrawlResult(
        job_id=context.job_id or uuid.uuid4().hex, done=False, root=root, out_dir=str(destination)
    )
    with request_scope("crawl"):
        try:
            await asyncio.to_thread(claim_directory, result, roots, overwrite=overwrite)
            robots = await _robots(reader, root) if options.respect_robots else None
            walk_context = replace(context, reader=reader, overwrite=overwrite)
            result = await _walk(engine, result, options, walk_context, robots, roots)
            await asyncio.to_thread(write_index, result, roots)
            if context.progress:
                context.progress(result)
            return result
        finally:
            if context.reader is None:
                await reader.close()


async def _start_walk(
    engine: ScrapeEngine,
    initial: CrawlResult,
    options: CrawlOptions,
    context: CrawlContext,
    robots: RobotsPolicy | None,
) -> tuple[CrawlResult, Document | None, RobotsPolicy | None]:
    if not robots or not robots.error:
        if _excluded(initial.root, options) or (
            robots and not robots.can_fetch("hearth", initial.root)
        ):
            return initial.model_copy(update={"done": True}), None, robots
        document = await scrape_page(engine, initial.root)
        if document.ok:
            final_root = normalize_url(document.final_url, keep_route=True)
            if final_root != initial.root:
                initial = initial.model_copy(update={"root": final_root})
                if options.respect_robots:
                    assert context.reader is not None
                    robots = await _robots(context.reader, final_root)
        if not robots or not robots.error:
            if robots and not robots.can_fetch("hearth", initial.root):
                return initial.model_copy(update={"done": True}), None, robots
            return initial, document, robots
    page = CrawlPage(url=initial.root, status="error", title=robots.error)
    return initial.model_copy(update={"pages": (page,), "done": True}), None, robots


async def _walk(
    engine: ScrapeEngine,
    initial: CrawlResult,
    options: CrawlOptions,
    context: CrawlContext,
    robots: RobotsPolicy | None,
    roots: Sequence[Path],
) -> CrawlResult:
    root_url = initial.root
    seen = {root_url}
    initial, document, robots = await _start_walk(engine, initial, options, context, robots)
    if document is None:
        return initial
    seen.add(initial.root)
    # An empty include keeps the crawl in the start URL's folder; "/*" asks for the site.
    folder = "" if options.include else start_scope(root_url, initial.root)
    outside = 0
    page, written, _ = await store_unique(
        document, root_url, 1, initial, roots, {}, overwrite=context.overwrite
    )
    result = initial.model_copy(update={"pages": (page,), "failure": route_failure((document,))})
    documents: tuple[Document, ...] = (document,)
    for depth in range(options.max_depth + 1):
        frontier: list[str] = []
        if depth < options.max_depth and len(result.pages) < options.limit:
            for parent in documents:
                links = parent.links if parent.ok else ()
                for link in await asyncio.to_thread(normal_links, initial.root, links):
                    if link in seen or len(seen) >= 50_000:
                        continue
                    seen.add(link)
                    if _excluded(link, options):
                        continue
                    if not _in_scope(link, initial.root, options, folder):
                        outside += 1
                    elif not robots or robots.can_fetch("hearth", link):
                        frontier.append(link)
        frontier = frontier[: options.limit - len(result.pages)]
        result = result.model_copy(update={"queued": len(frontier)})
        if context.scope_seen:
            context.scope_seen(CrawlScope(folder, outside))
        await publish_index(result, roots, context.progress)
        if not frontier:
            break
        result, documents, written = await walk_level(
            engine, result, frontier, context, roots, written
        )
        # Links to a page that was read at another address are not read again.
        seen.update(page.url for page in result.pages)
    return result.model_copy(update={"queued": 0, "done": True})
