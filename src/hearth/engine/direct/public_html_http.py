"""One ordinary HTTP read before rendering a publicly readable page."""

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from hearth.engine.browser.pass_use import PassUse
from hearth.engine.detect.verdict import detect
from hearth.engine.direct.client import (
    BodyTooLarge,
    DataFile,
    DirectClient,
    RawResource,
    UnusablePublicBody,
    content_kind,
    varies_on_accept,
)
from hearth.engine.direct.resources import from_raw
from hearth.engine.direct.static_html import read_html
from hearth.engine.impersonate.controller import BrowserHTTP
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.origin import normalize_origin
from hearth.policy.throttle import asks_to_wait
from hearth.reading.request_budget import RequestBudget, current_budget, request_deadline


@dataclass(frozen=True, slots=True)
class PublicRead:
    raw: RawResource
    document: Document | None


def render_required(url: str, options: ScrapeOptions) -> bool:
    return bool(
        options.mode != "main"
        or options.screenshots
        or options.wait_for is not None
        or options.include_images
        or options.first_page != 1
        or urlsplit(url).fragment
    )


def read_response(
    raw: RawResource, options: ScrapeOptions, deadline: float | None = None
) -> Document | None:
    """Interpret an ordinary public HTTP response, retaining refusals for offline replay."""
    if asks_to_wait(raw.status, raw.headers.get("retry-after"), raw.headers):
        return Document(
            url=raw.url,
            final_url=raw.final_url,
            http_status=raw.status,
            fetched_at=raw.fetched_at,
            status="blocked",
            tier="direct",
            block=BlockInfo(
                kind="rate_limited",
                # A 503 that names a wait is an outage, not a rate limit (RFC 9110 15.6.4).
                evidence="HTTP 503 service unavailable"
                if raw.status == 503
                else f"HTTP {raw.status} rate limit",
                suggestion="Wait before retrying.",
            ),
            meta={"retry_after": raw.headers["retry-after"]}
            if "retry-after" in raw.headers
            else {},
        )
    kind = content_kind(raw.body, raw.headers.get("content-type", ""))
    json_not_found = raw.status == 404 and kind == "json"
    if (raw.status >= 300 and not json_not_found) or raw.headers.get(
        "cf-mitigated", ""
    ).lower() == "challenge":
        if varies_on_accept(raw.status, raw.headers) and raw.body.strip().lower() in {
            b"not acceptable",
            b"406 not acceptable",
        }:
            return None
        verdict = detect(raw.status, raw.headers, raw.final_url, "", "", "")
        if verdict.status == "ok" and raw.status in {400, 405, 415}:
            # Request format or method unsupported. Let Chrome render unless there is a
            # positive access wall in the response itself.
            return read_html(raw, options) if kind == "html" else None
        if verdict.status == "ok" and 300 <= raw.status < 400:
            return None
        return Document(
            url=raw.url,
            final_url=raw.final_url,
            status=verdict.status if verdict.status != "ok" else "error",
            http_status=raw.status,
            tier="direct",
            fetched_at=raw.fetched_at,
            block=verdict.block,
            error=f"HTTP {raw.status}" if verdict.status == "ok" else None,
        )
    return (
        read_html(raw, options)
        if kind == "html"
        else from_raw(raw, deadline=deadline, first_page=options.first_page)
    )


def refused_public_http(document: Document) -> bool:
    return document.meta.get("public_http") == "true" and document.status in {
        "blocked",
        "login_wall",
        "consent_wall",
    }


class PublicHTMLHTTP:
    def __init__(self, control: BrowserHTTP, passes: PassUse) -> None:
        self.control = control
        self.passes = passes
        self.client: DirectClient | None = None

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()

    def _eligible(self, url: str, options: ScrapeOptions) -> bool:
        if not self.control.enabled(options, public_html=True) or render_required(url, options):
            return False
        origins = self.control.settings.connected_browser.login_fallback_origins
        if origins:
            try:
                return normalize_origin(url) not in origins
            except ValueError:
                return False
        return True

    async def can_reuse(self, document: Document, options: ScrapeOptions) -> bool:
        return document.meta.get("public_http") != "true" or (
            self._eligible(document.url, options) and await self.control.allowed(document)
        )

    async def read(self, url: str, options: ScrapeOptions, deadline: float) -> PublicRead | None:
        if not self._eligible(url, options):
            return None
        # An operator-granted pass belongs to the browser; keep its normal first navigation.
        if await self.passes.newer_than(url, datetime.fromtimestamp(0, UTC)):
            return None
        seconds = min(
            self.control.settings.browser_http.timeout_s,
            (request_deadline(deadline) - time.monotonic()) / 2,
        )
        if seconds < 1:
            return None
        if self.client is None:
            self.client = DirectClient(self.control.gate, public_html=True)
        budget = current_budget.get()
        try:
            async with RequestBudget(seconds, exclude_queue=bool(budget and budget.exclude_queue)):
                raw = await self.client.fetch(url, timeout=seconds)
        except DataFile:
            raise
        except (
            TimeoutError,
            httpx.TimeoutException,
            httpx.DecodingError,
            BodyTooLarge,
            UnusablePublicBody,
        ):
            return None
        document = await asyncio.to_thread(read_response, raw, options, request_deadline(deadline))
        if document:
            document = document.model_copy(
                update={"meta": {**document.meta, "public_http": "true"}}
            )
        return PublicRead(raw, document)
