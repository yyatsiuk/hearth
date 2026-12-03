"""Find a site's pages from its sitemaps, bounded in files, URLs and time.

Order of discovery (sitemaps.org and RFC 9309):
1. `Sitemap:` lines in robots.txt, then `/sitemap.xml` and `/sitemap_index.xml`. An index's
   children are read most relevant first: those sharing a word with the asked path.
2. Only when nothing found lists a page under the asked path: `sitemap.xml` in that path's
   directories, deepest first (docs.astral.sh has none at the root, one at `/uv/`).
3. Only when still nothing: a Sphinx inventory in those directories (docs.python.org).
"""

import asyncio
import heapq
import logging
import re
import time
from collections import deque
from collections.abc import Awaitable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from hearth.crawl.site_reader import SITEMAP_MAX_URLS, SiteReader, normal_links, same_site, site_url
from hearth.crawl.sitemap_parse import SitemapRead
from hearth.crawl.sphinx_inventory import inventory_pages

__all__ = [
    "Discovery",
    "begin",
    "discover",
    "finish",
    "read_named",
    "scope_of",
    "start_scope",
    "under",
]

logger = logging.getLogger(__name__)
# Measured 2026-11-19: Kubernetes reads 17 sitemaps, redis.io's index names 26.
MAX_FILES = 50
# The whole discovery; the daemon client gives a map call 130 s and the page read takes 30.
DISCOVERY_SECONDS = 45.0
# One sitemap; a slow one must not take the time of the others.
SITEMAP_SECONDS = 30.0
# Sitemaps read at once; host admission still decides (two per host at the start of a job).
CONCURRENCY = 2
# Past a sitemap's own time limit, the most a read may still take (its headers, its turn).
WAIT_MARGIN = 3.0
MAX_URLS = SITEMAP_MAX_URLS
PATH_DIRS = 3
INVENTORY_MAX_BYTES = 16 * 1024 * 1024


def scope_of(url: str) -> str:
    """The asked directory: `/3/index.html` -> `/3/`; `/terraform/docs` -> `/terraform/docs`."""
    path = urlsplit(url).path or "/"
    last = path.rsplit("/", 1)[-1]
    return path[: len(path) - len(last)] if "." in last else path


def under(url: str, scope: str) -> bool:
    path = urlsplit(url).path or "/"
    return path.startswith(scope) and (scope.endswith("/") or path[len(scope) :][:1] in ("", "/"))


def start_scope(asked: str, final: str) -> str:
    """The directory a map or crawl was asked about, once the start page's redirects are known.

    The asked directory while the redirect stays inside it (prometheus.io `/docs/` lands on
    `/docs/introduction/overview/`: `/docs/`); the site root stays the whole site. A redirect
    that leaves it keeps the final URL's folder that ends like the asked one
    (docs.pydantic.dev `/latest/` lands on pydantic.dev
    `/docs/validation/latest/get-started/`: `/docs/validation/latest/`), else the final
    URL's own directory.
    """
    scope = scope_of(asked)
    if scope == "/" or (same_site(asked, final) and under(final, scope)):
        return scope
    tail = scope.rstrip("/") + "/"
    landed = scope_of(final).rstrip("/") + "/"
    parts = [part for part in landed.split("/") if part]
    for end in range(1, len(parts) + 1):  # shallowest first: the widest matching folder
        folder = "/" + "/".join(parts[:end]) + "/"
        if folder.endswith(tail):
            return folder
    return scope_of(final)


def _words(text: str) -> set[str]:
    return {word for word in re.split(r"[^a-z0-9]+", text.casefold()) if word}


@dataclass(frozen=True)
class Discovery:
    urls: tuple[str, ...]
    notes: tuple[str, ...]


@dataclass
class _Run:
    """One discovery's working state; owned by `discover` and never shared."""

    reader: SiteReader
    root: str
    scope: str
    deadline: float
    queue: list[tuple[int, int, str]] = field(default_factory=list)
    queued: set[str] = field(default_factory=set)
    probes: set[str] = field(default_factory=set)
    urls: dict[str, None] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    files: int = 0
    sitemaps: int = 0
    seq: int = 0
    named_s: float = 0.0
    abandoned: bool = False

    def push(self, url: str, rank: int) -> None:
        if url not in self.queued:
            self.queued.add(url)
            self.seq += 1
            heapq.heappush(self.queue, (rank, self.seq, url))

    def found_under_scope(self) -> bool:
        start = urlsplit(self.root).path
        return any(under(u, self.scope) and urlsplit(u).path != start for u in self.urls)

    def room(self) -> bool:
        return (
            self.files < MAX_FILES
            and len(self.urls) < MAX_URLS
            and time.monotonic() < self.deadline
        )


async def discover(reader: SiteReader, root: str, scope: str | None = None) -> Discovery:
    """`scope` is the asked directory; by default the root URL's own."""
    run = begin(reader, root, scope_of(root) if scope is None else scope)
    await read_named(run)
    return await finish(run, root)


def begin(reader: SiteReader, root: str, scope: str) -> "_Run":
    """A discovery that `read_named` can start before the start page's final URL is known."""
    return _Run(reader, root, scope, time.monotonic() + DISCOVERY_SECONDS)


async def read_named(run: "_Run", *, early: bool = False) -> None:
    """Step 1: robots.txt's sitemaps, `/sitemap.xml`, then `/sitemap_index.xml` only when no
    sitemap answered. It needs the site and the asked directory, not the start page.

    `early` (before the start page has landed) does not follow robots.txt to another host and
    gives up when it gets no answer: a site whose robots.txt redirects away has usually moved,
    and its new host's paced requests belong to the page read and the discovery after it.
    """
    started = time.monotonic()
    origin = urljoin(run.root, "/")
    robots = await run.reader.fetch(
        urljoin(origin, "robots.txt"), run.root, cross_host_redirects=not early
    )
    if early and robots.status == 0:
        run.abandoned = True
        return
    if robots.pause:
        run.notes.append(robots.pause)
    seeds = _robots_sitemaps(robots.body) if robots.status == 200 else ()
    named = await asyncio.to_thread(normal_links, run.root, seeds)
    guesses = (urljoin(origin, "sitemap.xml"), urljoin(origin, "sitemap_index.xml"))
    run.probes.update(set(guesses) - set(named))
    for url in (*named, guesses[0]):
        run.push(url, 0)
    await _drain(run)
    if not run.sitemaps:  # a common second name, asked only when nothing else answered
        run.push(guesses[1], 0)
        await _drain(run)
    run.named_s = time.monotonic() - started


async def finish(run: "_Run", landed: str) -> Discovery:
    """Steps 2 and 3, which ask whether anything but the start page (`landed`, the start
    URL after redirects, on the run's site) is under the asked directory. Time spent waiting
    for the start page between the steps does not count against the discovery's limit."""
    run.root = landed
    run.deadline = max(run.deadline, time.monotonic() + DISCOVERY_SECONDS - run.named_s)
    origin = urljoin(run.root, "/")
    if run.scope != "/" and not run.found_under_scope():
        for depth, folder in enumerate(_folders(run.scope)):
            probe = urljoin(origin, folder + "sitemap.xml")
            run.probes.add(probe)
            run.push(probe, -1000 + depth)
        await _drain(run)
    if run.scope != "/" and not run.found_under_scope():
        await _inventory(run, origin)
    if run.scope != "/" and not run.found_under_scope():
        run.notes.append(
            f"No sitemap lists pages under {run.scope}; the URLs under it come from the start "
            "page's links. To follow links further, crawl the start page with a depth."
        )
    return Discovery(tuple(run.urls), tuple(run.notes))


def _robots_sitemaps(body: bytes) -> tuple[str, ...]:
    lines = body.decode("utf-8", errors="replace").splitlines()
    return tuple(
        line.split(":", 1)[1].strip()
        for line in (raw.strip() for raw in lines)
        if line.lower().startswith("sitemap:")
    )


def _folders(scope: str) -> tuple[str, ...]:
    """The scope's directories, deepest first, without the root: `/a/b/c` -> /a/b/c/, /a/b/."""
    parts = [part for part in scope.split("/") if part]
    folders = ["/" + "/".join(parts[:end]) + "/" for end in range(len(parts), 0, -1)]
    return tuple(folders[:PATH_DIRS])


async def _drain(run: _Run) -> None:
    """Read queued sitemaps, `CONCURRENCY` at a time, committing results in start order."""
    pending: deque[tuple[str, asyncio.Task[SitemapRead | None]]] = deque()
    try:
        while True:
            while run.queue and len(pending) < CONCURRENCY and run.room():
                _, _, url = heapq.heappop(run.queue)
                run.files += 1
                seconds = max(min(SITEMAP_SECONDS, run.deadline - time.monotonic()), 0.1)
                read = _bounded(run.reader.read_sitemap(url, run.root, seconds=seconds), seconds)
                pending.append((url, asyncio.create_task(read)))
            if not pending:
                break
            url, task = pending.popleft()
            await _commit(run, url, await task)
    finally:
        for _, task in pending:
            task.cancel()
        await asyncio.gather(*(task for _, task in pending), return_exceptions=True)
    _note_unread(run)


async def _bounded(read: Awaitable[SitemapRead | None], seconds: float) -> SitemapRead | None:
    """A wait for the host's turn (a Retry-After cooldown) must not outlast the deadline."""
    try:
        async with asyncio.timeout(seconds + WAIT_MARGIN):
            return await read
    except TimeoutError:
        logger.warning({"operation": "diagnostic", "event": "sitemap_wait_timeout"})
        return None


async def _commit(run: _Run, url: str, read: SitemapRead | None) -> None:
    if read is None or read.kind == "none":
        # A named sitemap that failed is reported; a guessed one (a path probe) is not.
        if read is not None and read.cut and url not in run.probes:
            run.notes.append(f"{url} could not be read: {read.cut}.")
        return
    run.sitemaps += 1
    links = await asyncio.to_thread(normal_links, run.root, read.urls)
    if read.cut:
        kept = f"its first {len(links):,} URLs are kept"
        run.notes.append(f"{url} was cut at {read.cut}; {kept}.")
    if read.kind == "index":
        # Children sharing more words with the asked path first (MDN: en-us for /en-US/).
        wanted = _words(run.scope)
        for link in links:
            run.push(link, -len(wanted & _words(urlsplit(link).path)))
        return
    for link in links:
        if len(run.urls) >= MAX_URLS:
            break
        run.urls[link] = None


def _note_unread(run: _Run) -> None:
    if not run.queue:
        return
    if len(run.urls) >= MAX_URLS:
        reason = f"the cap of {MAX_URLS:,} URLs was reached"
    elif run.files >= MAX_FILES:
        reason = f"the cap of {MAX_FILES} sitemap files was reached"
    else:
        reason = f"the {DISCOVERY_SECONDS:g} s limit for sitemaps was reached"
    count = len(run.queue)
    what = "1 sitemap was" if count == 1 else f"{count} sitemaps were"
    run.notes.append(f"{what} not read: {reason}.")
    logger.warning({"operation": "diagnostic", "event": "sitemaps_unread", "count": len(run.queue)})
    run.queue.clear()


async def _inventory(run: _Run, origin: str) -> None:
    for folder in _folders(run.scope):
        if not run.room():
            return
        run.files += 1
        base = urljoin(origin, folder)
        response = await run.reader.fetch(urljoin(base, "objects.inv"), run.root)
        if response.status != 200:
            continue
        pages, cut = await asyncio.to_thread(
            inventory_pages,
            response.body,
            base,
            max_bytes=INVENTORY_MAX_BYTES,
            max_urls=MAX_URLS - len(run.urls),
        )
        links = [link for raw in pages if (link := site_url(run.root, raw))]
        if not links:
            continue
        run.urls.update(dict.fromkeys(links))
        run.notes.append(
            f"No sitemap lists pages under {run.scope}; {len(links):,} come from the Sphinx "
            f"inventory {urljoin(base, 'objects.inv')}" + (f", cut at {cut}." if cut else ".")
        )
        return
