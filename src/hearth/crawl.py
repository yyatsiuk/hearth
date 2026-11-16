"""Bounded sitemap discovery and breadth-first, robots-aware site crawls."""

import asyncio
import gzip
import io
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx

from hearth.config import Settings
from hearth.crawl_walk import page_filename, publish_index, route_failure, store_page, walk_level
from hearth.daemon.documents import scrape_page
from hearth.daemon.http import BoundedTransport
from hearth.daemon.robots import RobotsPolicy, parse_robots
from hearth.egress.transport import RoutedTransport, check_response_peer
from hearth.engine.router import Engine
from hearth.models import CrawlOptions, CrawlPage, CrawlResult, Document
from hearth.output import allowed_roots, claim_directory, resolve_output, write_index
from hearth.policy import PolicyGate, normalize_url
from hearth.ports import DispatchLease, Gatekeeper, ScrapeEngine
from hearth.request_budget import dispatch_trace, network_slot
from hearth.request_context import request_scope

__all__ = ["CrawlContext", "SiteReader", "crawl_site", "map_site", "page_filename", "same_site"]

logger = logging.getLogger(__name__)
MAX_SITEMAP_BYTES = 10 * 1024 * 1024
MAX_HTTP_BYTES = 2 * 1024 * 1024


def same_site(root: str, url: str) -> bool:
    a, b = urlsplit(normalize_url(root)), urlsplit(normalize_url(url))
    return a.hostname == b.hostname and a.port == b.port and b.scheme in ("http", "https")


def _site_url(root: str, link: str) -> str | None:
    try:
        url = normalize_url(urljoin(root, link))
        return url if same_site(root, url) else None
    except (ValueError, UnicodeError):
        return None


@dataclass(frozen=True)
class Fetch:
    status: int
    body: bytes = b""
    location: str | None = None
    retry_after: str | None = None


class SiteReader:
    def __init__(
        self, *, gate: Gatekeeper | None = None, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.gate = gate or PolicyGate()
        self._http = httpx.AsyncClient(
            timeout=15,
            follow_redirects=False,
            transport=BoundedTransport(transport or RoutedTransport(self.gate)),
            trust_env=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def fetch(self, url: str, root: str, *, cross_host_redirects: bool = False) -> Fetch:
        current = await asyncio.to_thread(_site_url, root, url)
        for _ in range(6):
            if current is None:
                logger.warning({"operation": "diagnostic", "event": "discovery_off_site"})
                return Fetch(0)
            async with network_slot(self.gate, current) as lease:
                admission = lease.admission
                if not admission.allowed:
                    logger.warning(
                        {
                            "operation": "diagnostic",
                            "event": "discovery_refused",
                            "host": urlsplit(current).hostname,
                        }
                    )
                    return Fetch(0)
                started = time.monotonic()
                try:
                    async with asyncio.timeout(15):
                        result = await self._fetch_once(current, lease)
                except (httpx.HTTPError, TimeoutError, PermissionError) as exc:
                    if isinstance(self.gate, PolicyGate):
                        self.gate.record_response(
                            current,
                            status=(
                                "timeout"
                                if isinstance(exc, (TimeoutError, httpx.TimeoutException))
                                else "error"
                            ),
                            latency_s=time.monotonic() - started,
                        )
                    logger.warning(
                        {
                            "operation": "diagnostic",
                            "event": "discovery_failed",
                            "host": urlsplit(current).hostname,
                            "reason": type(exc).__name__,
                        }
                    )
                    return Fetch(0)
                if isinstance(self.gate, PolicyGate):
                    self.gate.record_response(
                        current,
                        status="ok" if 200 <= result.status < 300 else "error",
                        http_status=result.status,
                        latency_s=time.monotonic() - started,
                        retry_after=result.retry_after,
                    )
            if result.status not in (301, 302, 303, 307, 308):
                return result
            redirected = urljoin(current, result.location or "")
            try:
                current = (
                    normalize_url(redirected)
                    if cross_host_redirects
                    else _site_url(root, redirected)
                )
            except (ValueError, UnicodeError):
                current = None
        logger.warning({"operation": "diagnostic", "event": "discovery_redirect_limit"})
        return Fetch(0)

    async def _fetch_once(self, url: str, lease: DispatchLease) -> Fetch:
        async with self._http.stream(
            "GET", url, extensions={"trace": dispatch_trace(lease)}
        ) as response:
            await lease.acknowledge()
            check_response_peer(self.gate, response)
            chunks: list[bytes] = []
            length = 0
            async for chunk in response.aiter_raw():
                length += len(chunk)
                if length > MAX_HTTP_BYTES:
                    logger.warning({"operation": "diagnostic", "event": "discovery_byte_limit"})
                    return Fetch(0)
                chunks.append(chunk)
            return Fetch(
                response.status_code,
                b"".join(chunks),
                response.headers.get("location"),
                response.headers.get("retry-after"),
            )


def _sitemap(body: bytes) -> tuple[bool, tuple[str, ...]]:
    try:
        if body.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                body = stream.read(MAX_SITEMAP_BYTES + 1)
        if (
            len(body) > MAX_SITEMAP_BYTES
            or b"<!DOCTYPE" in body.upper()
            or b"<!ENTITY" in body.upper()
        ):
            raise ValueError("Unsafe or oversized sitemap")
        tree = ElementTree.fromstring(body)  # noqa: S314 - no DTD/entity declarations accepted
        index = tree.tag.rsplit("}", 1)[-1] == "sitemapindex"
        urls = tuple(
            element.text.strip()
            for element in tree.iter()
            if element.tag.rsplit("}", 1)[-1] == "loc" and element.text
        )
        return index, urls[:50_000]
    except (ElementTree.ParseError, OSError, EOFError, ValueError) as exc:
        logger.warning(
            {"operation": "diagnostic", "event": "sitemap_invalid", "reason": type(exc).__name__}
        )
        return False, ()


async def _sitemap_urls(reader: SiteReader, root: str) -> tuple[str, ...]:
    origin = urljoin(root, "/")
    robots = await reader.fetch(urljoin(origin, "robots.txt"), root, cross_host_redirects=True)
    seeds = [
        line.split(":", 1)[1].strip()
        for line in robots.body.decode("utf-8", errors="replace").splitlines()
        if line.lower().startswith("sitemap:")
    ]
    normalized = await asyncio.to_thread(
        _normal_links,
        root,
        (*seeds, urljoin(origin, "sitemap.xml"), urljoin(origin, "sitemap_index.xml")),
    )
    queue = deque(normalized)
    queued = set(normalized)
    visited: set[str] = set()
    urls: dict[str, None] = {}
    while queue and len(visited) < 20 and len(urls) < 50_000:
        candidate = queue.popleft()
        if candidate in visited:
            continue
        visited.add(candidate)
        response = await reader.fetch(candidate, root)
        if response.status != 200:
            continue
        index, links = await asyncio.to_thread(_parsed_sitemap, response.body, root)
        for url in links:
            if index:
                if url not in queued and len(queued) < 50_000:
                    queued.add(url)
                    queue.append(url)
            elif len(urls) < 50_000:
                urls[url] = None
    return tuple(urls)


def _normal_links(root: str, links: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(link for raw in links if (link := _site_url(root, raw)) is not None))


def _parsed_sitemap(body: bytes, root: str) -> tuple[bool, tuple[str, ...]]:
    index, links = _sitemap(body)
    return index, _normal_links(root, links)


async def map_site(
    engine: ScrapeEngine,
    url: str,
    search: str | None = None,
    limit: int = 500,
    *,
    reader: SiteReader | None = None,
) -> tuple[str, ...]:
    if not 1 <= limit <= 50_000:
        raise ValueError("map limit must be between 1 and 50000")
    root = normalize_url(url)
    own_reader = reader is None
    reader = reader or SiteReader()
    try:
        document = await scrape_page(engine, root)
        root = normalize_url(document.final_url)
        urls = await _sitemap_urls(reader, root)
        links = await asyncio.to_thread(_normal_links, root, document.links)
        merged = dict.fromkeys((*urls, *links))
        return tuple(
            url for url in merged if search is None or search.casefold() in url.casefold()
        )[:limit]
    finally:
        if own_reader:
            await reader.close()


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
    reason = f"robots.txt unavailable (HTTP {response.status}); no pages fetched"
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
class CrawlContext:
    reader: SiteReader | None = None
    roots: tuple[Path, ...] | None = None
    progress: Callable[[CrawlResult], None] | None = None
    job_id: str = ""
    overwrite: bool = False
    workers: int = 8

    def __post_init__(self) -> None:
        if self.workers < 1:
            raise ValueError("crawl workers must be positive")


def _included(url: str, root: str, options: CrawlOptions) -> bool:
    path = urlsplit(url).path
    return not any(fnmatchcase(path, glob) for glob in options.exclude) and (
        url == root
        or not options.include
        or any(fnmatchcase(path, glob) for glob in options.include)
    )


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
    root = normalize_url(url)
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
        if not _included(initial.root, initial.root, options) or (
            robots and not robots.can_fetch("hearth", initial.root)
        ):
            return initial.model_copy(update={"done": True}), None, robots
        document = await scrape_page(engine, initial.root)
        if document.ok:
            final_root = normalize_url(document.final_url)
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
    page = await store_page(document, root_url, 1, initial, roots, overwrite=context.overwrite)
    result = initial.model_copy(update={"pages": (page,), "failure": route_failure((document,))})
    documents: tuple[Document, ...] = (document,)
    for depth in range(options.max_depth + 1):
        frontier: list[str] = []
        if depth < options.max_depth and len(result.pages) < options.limit:
            for parent in documents:
                links = parent.links if parent.ok else ()
                for link in await asyncio.to_thread(_normal_links, initial.root, links):
                    if link not in seen and len(seen) < 50_000:
                        seen.add(link)
                        if _included(link, initial.root, options) and (
                            not robots or robots.can_fetch("hearth", link)
                        ):
                            frontier.append(link)
        frontier = frontier[: options.limit - len(result.pages)]
        result = result.model_copy(update={"queued": len(frontier)})
        await publish_index(result, roots, context.progress)
        if not frontier:
            break
        result, documents = await walk_level(engine, result, frontier, context, roots)
    return result.model_copy(update={"queued": 0, "done": True})
