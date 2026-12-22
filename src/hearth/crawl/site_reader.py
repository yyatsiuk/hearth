"""Bounded plain-HTTP reads for site discovery: robots.txt, sitemaps, inventories.

Every request goes through host admission and pacing (`network_slot`), stays on the
site across redirects, and is bounded in bytes and time.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from hearth.crawl.sitemap_parse import SitemapRead, SitemapStream
from hearth.egress.http import BODY_RULES, BodyRules, BoundedTransport
from hearth.egress.transport import RoutedTransport, check_response_peer
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.ports import DispatchLease, Gatekeeper
from hearth.reading.request_budget import dispatch_trace, network_slot
from hearth.request_context import discovery_file
from hearth.text.urls import log_url_host, normalize_url

__all__ = ["Fetch", "SiteReader", "normal_links", "same_site", "site_url"]

logger = logging.getLogger(__name__)
MAX_HTTP_BYTES = 2 * 1024 * 1024
FETCH_SECONDS = 15.0
# A sitemap holds at most 50,000 URLs and 50 MB uncompressed (sitemaps.org protocol).
SITEMAP_MAX_BYTES = 50 * 1024 * 1024
SITEMAP_MAX_URLS = 50_000

Consume = Callable[[httpx.Response], Awaitable["Fetch"]]


def same_site(root: str, url: str) -> bool:
    a, b = urlsplit(normalize_url(root)), urlsplit(normalize_url(url))
    return a.hostname == b.hostname and a.port == b.port and b.scheme in ("http", "https")


def site_url(root: str, link: str, *, keep_route: bool = False) -> str | None:
    """The link as an address on the root's site, or None. `keep_route` keeps a client-side
    route (`#/north`): a page address is not a network address."""
    try:
        url = normalize_url(urljoin(root, link), keep_route=keep_route)
        return url if same_site(root, url) else None
    except (ValueError, UnicodeError):
        return None


def normal_links(root: str, links: Sequence[str]) -> tuple[str, ...]:
    """The distinct pages the links name: two routes of one script are two pages, a plain
    anchor is its document."""
    return tuple(
        dict.fromkeys(
            link for raw in links if (link := site_url(root, raw, keep_route=True)) is not None
        )
    )


@dataclass(frozen=True)
class Fetch:
    status: int
    body: bytes = b""
    location: str | None = None
    retry_after: str | None = None
    sitemap: SitemapRead | None = None
    pause: str | None = None


class SiteReader:
    def __init__(
        self, *, gate: Gatekeeper | None = None, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.gate = gate or PolicyGate()
        self._http = httpx.AsyncClient(
            timeout=FETCH_SECONDS,
            follow_redirects=False,
            transport=BoundedTransport(transport or RoutedTransport(self.gate)),
            trust_env=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def fetch(self, url: str, root: str, *, cross_host_redirects: bool = False) -> Fetch:
        """A whole response of at most 2 MB, unencoded, within 15 s; Fetch(0) otherwise."""
        return await self._request(
            url, root, _whole_body, BodyRules(MAX_HTTP_BYTES), FETCH_SECONDS, cross_host_redirects
        )

    async def read_sitemap(self, url: str, root: str, *, seconds: float) -> SitemapRead | None:
        """Stream one sitemap; at a cap or the time limit, what was read so far, marked cut.

        None when there is no sitemap there (404 or 410). Any other failure is a read of
        kind "none" whose `cut` says why, so the caller can say which sitemap it lost.
        """
        deadline = time.monotonic() + seconds

        async def consume(response: httpx.Response) -> Fetch:
            if response.status_code != 200:
                return _head_only(response)
            return Fetch(200, sitemap=await _stream_sitemap(response, deadline))

        # The outer limit only ends a read that never produced headers; the body stops itself.
        result = await self._request(
            url,
            root,
            consume,
            BodyRules(SITEMAP_MAX_BYTES, gzip=True),
            seconds + 2,
            False,
            sitemap=True,
        )
        if result.status == 200 and result.sitemap is not None:
            return result.sitemap
        if result.status in (404, 410):
            return None
        reason = result.pause or (
            f"HTTP {result.status}" if result.status else "no answer (refused or failed)"
        )
        kind = (
            "paused" if result.pause else f"http_{result.status}" if result.status else "no_answer"
        )
        logger.warning(
            {
                "operation": "diagnostic",
                "event": "sitemap_unavailable",
                "host": log_url_host(url),
                "reason": kind,
            }
        )
        return SitemapRead("none", cut=reason)

    async def _request(
        self,
        url: str,
        root: str,
        consume: Consume,
        rules: BodyRules,
        seconds: float,
        cross_host_redirects: bool,
        *,
        sitemap: bool = False,
    ) -> Fetch:
        current = await asyncio.to_thread(site_url, root, url)
        for hop in range(6):
            if current is None:
                logger.warning({"operation": "diagnostic", "event": "discovery_off_site"})
                return Fetch(0)
            # Redirect destinations use ordinary pacing until identified as discovery files.
            token = discovery_file.set(
                hop == 0 and (sitemap or urlsplit(current).path == "/robots.txt")
            )
            try:
                result = await self._admitted(current, consume, rules, seconds)
            except HostCooldown as pause:
                return Fetch(0, pause=f"{pause.block.evidence} {pause.block.suggestion}")
            finally:
                discovery_file.reset(token)
            if result.status not in (301, 302, 303, 307, 308):
                return result
            redirected = urljoin(current, result.location or "")
            try:
                current = (
                    normalize_url(redirected)
                    if cross_host_redirects
                    else site_url(root, redirected)
                )
            except (ValueError, UnicodeError):
                current = None
        logger.warning({"operation": "diagnostic", "event": "discovery_redirect_limit"})
        return Fetch(0)

    async def _admitted(
        self, url: str, consume: Consume, rules: BodyRules, seconds: float
    ) -> Fetch:
        deadline = asyncio.get_running_loop().time() + seconds
        async with network_slot(self.gate, url, deadline=deadline) as lease:
            if not lease.admission.allowed:
                logger.warning(
                    {
                        "operation": "diagnostic",
                        "event": "discovery_refused",
                        "host": urlsplit(url).hostname,
                    }
                )
                return Fetch(0)
            started = time.monotonic()
            try:
                async with asyncio.timeout(seconds):
                    result = await self._fetch_once(url, lease, consume, rules)
            except (httpx.HTTPError, TimeoutError, PermissionError) as exc:
                self._record(url, started, exc=exc)
                logger.warning(
                    {
                        "operation": "diagnostic",
                        "event": "discovery_failed",
                        "host": urlsplit(url).hostname,
                        "reason": type(exc).__name__,
                    }
                )
                return Fetch(0)
            self._record(url, started, result=result)
            return result

    def _record(
        self,
        url: str,
        started: float,
        *,
        result: Fetch | None = None,
        exc: BaseException | None = None,
    ) -> None:
        if not isinstance(self.gate, PolicyGate):
            return
        latency = time.monotonic() - started
        if result is None:
            timed_out = isinstance(exc, (TimeoutError, httpx.TimeoutException))
            self.gate.record_response(
                url, status="timeout" if timed_out else "error", latency_s=latency
            )
            return
        self.gate.record_response(
            url,
            status="ok" if 200 <= result.status < 300 else "error",
            http_status=result.status,
            latency_s=latency,
        )

    async def _fetch_once(
        self, url: str, lease: DispatchLease, consume: Consume, rules: BodyRules
    ) -> Fetch:
        extensions = {"trace": dispatch_trace(lease), BODY_RULES: rules}
        lease.expect_reply()
        async with self._http.stream("GET", url, extensions=extensions) as response:
            lease.answered()
            await lease.acknowledge()
            check_response_peer(self.gate, response)
            if isinstance(self.gate, PolicyGate):
                self.gate.record_cooldown(
                    url, response.headers.get("retry-after"), http_status=response.status_code
                )
            return await consume(response)


def _head_only(response: httpx.Response) -> Fetch:
    return Fetch(
        response.status_code,
        location=response.headers.get("location"),
        retry_after=response.headers.get("retry-after"),
    )


async def _whole_body(response: httpx.Response) -> Fetch:
    chunks: list[bytes] = []
    length = 0
    async for chunk in response.aiter_raw():
        length += len(chunk)
        if length > MAX_HTTP_BYTES:
            logger.warning({"operation": "diagnostic", "event": "discovery_byte_limit"})
            return Fetch(0)
        chunks.append(chunk)
    head = _head_only(response)
    return Fetch(head.status, b"".join(chunks), head.location, head.retry_after)


async def _stream_sitemap(response: httpx.Response, deadline: float) -> SitemapRead:
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    stream = SitemapStream(
        gzip_encoded=encoding in ("gzip", "x-gzip"),
        max_bytes=SITEMAP_MAX_BYTES,
        max_urls=SITEMAP_MAX_URLS,
    )
    try:
        async with asyncio.timeout(max(deadline - time.monotonic(), 0)):
            async for chunk in response.aiter_raw():
                if not stream.feed(chunk):
                    break
    except TimeoutError:
        stream.stop("the time limit for one sitemap")
    except httpx.DecodingError:  # the bounded transport's wire byte limit
        stream.stop(f"the transfer cap of {SITEMAP_MAX_BYTES / 1024 / 1024:g} MB")
    except httpx.TransportError as exc:
        stream.stop(f"a network error ({type(exc).__name__})")
    read = stream.finish()
    if read.cut:
        logger.warning(
            {
                "operation": "diagnostic",
                "event": "sitemap_cut",
                "host": response.url.host,
                "reason": read.cut,
                "urls": len(read.urls),
            }
        )
    return read
