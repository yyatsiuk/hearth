"""Probe likely API addresses for a typed, publicly readable response."""

import asyncio
import logging
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from hearth.engine.browser.pass_use import PassUse
from hearth.engine.direct.client import (
    BodyTooLarge,
    DirectClient,
    RawResource,
    UnusablePublicBody,
    content_kind,
    looks_direct,
)
from hearth.engine.direct.public_html_http import PublicRead, read_response, render_required
from hearth.engine.direct.resources import from_raw
from hearth.models import Document, ScrapeOptions
from hearth.policy.throttle import asks_to_wait
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import RequestBudget, request_deadline

log = logging.getLogger(__name__)
PROBE_S = 1.5


def eligible(url: str, options: ScrapeOptions) -> bool:
    return (
        (urlsplit(url).hostname or "").startswith("api.")
        and options.browser_http is not False
        and not looks_direct(url)
        and not render_required(url, options)
    )


class APIData:
    def __init__(self, gate: Gatekeeper, passes: PassUse) -> None:
        self.client = DirectClient(gate, public_html=True, data_only=True)
        self.passes = passes

    async def close(self) -> None:
        await self.client.close()

    async def read(self, url: str, options: ScrapeOptions, deadline: float) -> PublicRead | None:
        if await self.passes.newer_than(url, datetime.fromtimestamp(0, UTC)):
            return None
        seconds = min(PROBE_S, (request_deadline(deadline) - time.monotonic()) / 3)
        if seconds < 0.1:
            return None
        try:
            # The parent still bounds the whole read, including a paced single request.
            async with RequestBudget(seconds, exclude_queue=True, probe=True):
                raw = await self.client.fetch_data(url, timeout=seconds)
        except (TimeoutError, httpx.HTTPError, BodyTooLarge, UnusablePublicBody) as exc:
            log.debug("API data probe deferred to ordinary reader (%s)", type(exc).__name__)
            return None
        document = await _typed_document(raw, options, request_deadline(deadline))
        if document is None:
            return None
        tag = {"public_http": "true"} if document.status == "blocked" else {}
        return PublicRead(
            raw, document.model_copy(update={"meta": {**document.meta, **tag, "api_http": "true"}})
        )

    async def can_reuse(self, document: Document, options: ScrapeOptions) -> bool:
        return document.meta.get("api_http") != "true" or (
            eligible(document.url, options)
            and not await self.passes.newer_than(document.url, document.fetched_at)
        )


async def _typed_document(
    raw: RawResource, options: ScrapeOptions, deadline: float
) -> Document | None:
    if asks_to_wait(raw.status, raw.headers.get("retry-after"), raw.headers):
        return read_response(raw, options, deadline)
    if raw.status == 404 and raw.body:
        document = read_response(raw, options, deadline)
        # An explained JSON 404 answers the API request. Other 404s still go to the page reader.
        return document if document is not None and document.content_type == "json" else None
    if (
        raw.status != 200
        or not raw.body
        or content_kind(raw.body, raw.headers.get("content-type", ""))
        not in {"json", "text", "xml"}
    ):
        return None
    document = await asyncio.to_thread(from_raw, raw, deadline=deadline)
    return document if document is not None and document.ok else None
