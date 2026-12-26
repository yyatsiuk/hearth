"""The public fetch ladder and its adapter, HTTP and rendered page tiers."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from typing import Protocol

import httpx
from playwright.async_api import Error

from hearth.cache.open_pages import OpenPages
from hearth.config import Settings
from hearth.egress.browser_errors import browser_error_label
from hearth.egress.errors import BROWSER_CLOSED, EgressUnavailable, browser_target_gone
from hearth.egress.selection import selected_route_name
from hearth.engine.adapters import google_files
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.errors import AdapterEndpointError
from hearth.engine.adapters.fetch import FetchContext
from hearth.engine.adapters.fetch import fetch as fetch_adapter
from hearth.engine.adapters.official_urls import target as official_target
from hearth.engine.adapters.plain_pages import whole_check
from hearth.engine.direct import api_data
from hearth.engine.direct.client import (
    BodyTooLarge,
    DataFile,
    DirectClient,
    RawResource,
    looks_direct,
)
from hearth.engine.direct.public_html_http import PublicHTMLHTTP, refused_public_http
from hearth.engine.direct.resources import from_raw
from hearth.engine.direct.unfinished import UnfinishedFiles, keeping
from hearth.engine.http_first.checks import unfilled_plain_read
from hearth.engine.http_first.controller import HTTPFirst
from hearth.engine.impersonate.controller import BrowserHTTP
from hearth.engine.ladder import outcomes
from hearth.engine.ladder.signed_in import PreferredReader, after_check
from hearth.engine.result import ScrapeResult
from hearth.engine.table.read import fetch_table, refused_download
from hearth.engine.video import reader as video
from hearth.models import Document, ScrapeOptions
from hearth.policy.host_pause import HostCooldown
from hearth.policy.throttle import asks_to_wait
from hearth.ports import Gatekeeper
from hearth.reading.early_answer import render_of, until_reply
from hearth.reading.focus import current_focus, table_url
from hearth.reading.request_budget import RequestBudget, current_budget, request_deadline
from hearth.reading.steps import step, timed
from hearth.request_context import copies_allowed, current_job, glancing, standing_in

log = logging.getLogger(__name__)


class PageReader(Protocol):
    async def read(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        *,
        use_passes: bool = False,
        prefetched: RawResource | None = None,
    ) -> ScrapeResult: ...


@dataclass(frozen=True, slots=True)
class _Adapted:
    result: ScrapeResult
    # True when the endpoint failed for its own reasons; the page itself may still be readable.
    endpoint_failed: bool


async def _adapter_endpoint_error(
    url: str, options: ScrapeOptions, deadline: float, exc: AdapterEndpointError
) -> _Adapted:
    failed_document = await asyncio.to_thread(
        from_raw,
        exc.resource,
        deadline=request_deadline(deadline),
        first_page=options.first_page,
    )
    if failed_document is None or failed_document.status == "ok":
        failed_document = outcomes.error(url, str(exc))
    if exc.quota and failed_document.block:
        block = failed_document.block.model_copy(update={"suggestion": exc.quota})
        failed_document = failed_document.model_copy(update={"block": block})
    result = ScrapeResult(
        failed_document.model_copy(update={"url": url, "final_url": url, "tier": "adapter"}),
        raw=exc.resource,
    )
    # 404/410 is the site's answer about the page (detect.py: not_found); any other
    # status is about the endpoint (quota, outage, refusal), so the page is still read.
    return _Adapted(result, endpoint_failed=exc.resource.status not in {404, 410})


class PublicLadder:
    """Read the public page through its eligible tiers in order."""

    def __init__(  # noqa: PLR0913 - Engine shares these resources with other tiers
        self,
        *,
        settings: Settings,
        gate: Gatekeeper,
        direct: DirectClient,
        endpoints: EndpointCooldown,
        browser_reader: PageReader,
        http_first: HTTPFirst,
        api: api_data.APIData,
        public_html: PublicHTMLHTTP,
        browser_http: BrowserHTTP,
        table_slots: asyncio.Semaphore,
        open_pages: OpenPages,
        unfinished: UnfinishedFiles | None = None,
    ) -> None:
        self.settings = settings
        self._open_pages = open_pages
        self._unfinished = unfinished
        self.gate = gate
        self.direct = direct
        self.endpoints = endpoints
        self.browser_reader = browser_reader
        self.http_first = http_first
        self._api_data = api
        self._public_html = public_html
        self._browser_http = browser_http
        self._table_slots = table_slots

    async def original(self, url: str, options: ScrapeOptions, deadline: float) -> ScrapeResult:
        # The tested vehicle recall adapter makes a single anonymous direct API GET.
        # Generic adapters can make several requests and some use credentials.
        record = official_target(url)
        if record is not None and record.kind == "vehicle":
            if await selected_route_name(self.gate, record.endpoint) != "direct":
                raise PermissionError("Original-public reads require a direct route")
            adapted = await self.adapt(url, options, deadline)
            if adapted is not None:
                return adapted.result
            raise ValueError("The public recall adapter returned no response")
        return await self.browser_reader.read(url, options, deadline)

    async def read(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        if video.handles(url):
            return ScrapeResult(await timed("video", video.read(url, self.gate, deadline)))
        if google_files.target(url) and (file := await self._google_file(url, options, deadline)):
            adapted: _Adapted | None = _Adapted(file, endpoint_failed=False)
        else:
            adapted = await timed("adapter", self.adapt(url, options, deadline))
        if adapted is None:
            if retry_on_block:
                return await self._ordinary(url, options, deadline)
            return await self.tiers(url, options, deadline, retry_on_block)
        if not adapted.endpoint_failed:
            return adapted.result
        if retry_on_block:
            plain = await self._past_used_up_limit(url, options, deadline, adapted.result)
            if plain is not None:
                return plain
        return await self._after_endpoint_failure(
            url, options, deadline, retry_on_block, adapted.result
        )

    async def _google_file(
        self, url: str, options: ScrapeOptions, deadline: float
    ) -> ScrapeResult | None:
        read = google_files.read(self.direct, url, options, request_deadline(deadline))
        if (file := await timed("direct", read)) is None:
            return None
        # Nothing else can read the file, so no other reader or copy is asked.
        return ScrapeResult(file[0], raw=file[1], stop_recovery=True)

    async def _ordinary(self, url: str, options: ScrapeOptions, deadline: float) -> ScrapeResult:
        """Only original pages without an adapter, when host policy permits retries."""
        if api_data.eligible(url, options):
            data = await timed("plain", self._api_data.read(url, options, deadline))
            if data is not None and data.document is not None:
                if (slot := standing_in.get()) is not None:
                    slot.declined()
                return ScrapeResult(data.document, raw=data.raw)
        elif (
            isinstance(read := after_check.get(), PreferredReader)
            and current_job.get() == "scrape"
            and not glancing.get()
            and standing_in.get() is None
            and copies_allowed.get()
            and not looks_direct(url)
        ):
            preferred = await timed("owner", read.before_public(url, options, deadline))
            if preferred is not None:
                return ScrapeResult(preferred, stop_recovery=True)
        return await self.http_first.read(
            url,
            options,
            deadline,
            lambda: self.tiers(url, options, deadline, True),
            lambda document, raw: ScrapeResult(document, raw=raw),
        )

    async def _past_used_up_limit(
        self, url: str, options: ScrapeOptions, deadline: float, failed: ScrapeResult
    ) -> ScrapeResult | None:
        """The page over plain HTTP, when its API's limit is used up and the HTML is whole."""
        if failed.raw is None or not self.endpoints.limited(failed.raw):
            return None
        if (whole := whole_check(url)) is None:
            return None
        plain = await self.http_first.whole_page(url, options, deadline, whole)
        if plain is None or plain.document is None:
            return None
        meta = {**plain.document.meta, "adapter_endpoint_failed": "true"}
        return ScrapeResult(plain.document.model_copy(update={"meta": meta}), raw=plain.raw)

    async def _after_endpoint_failure(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        retry_on_block: bool,
        failed: ScrapeResult,
    ) -> ScrapeResult:
        """Read the page itself; keep the endpoint's failure unless that read is ok."""
        try:
            result = await self.tiers(url, options, deadline, retry_on_block)
        except (HostCooldown, EgressUnavailable, asyncio.CancelledError):
            raise
        except Exception as exc:
            # The endpoint's reason (quota, outage) is the more accurate report than ours.
            label = browser_error_label(exc)
            log.info("Page read after an adapter endpoint failure failed (%s)", label)
        else:
            # An endpoint outage says nothing about the content of a successful independent read.
            if result.document.ok:
                meta = {**result.document.meta, "adapter_endpoint_failed": "true"}
                return replace(result, document=result.document.model_copy(update={"meta": meta}))
            if refused_public_http(result.document):
                return result
        diagnostics = failed.document.diagnostics
        diagnostics = diagnostics.model_copy(
            update={"warnings": (*diagnostics.warnings, "site_api_unavailable")}
        )
        return replace(
            failed, document=failed.document.model_copy(update={"diagnostics": diagnostics})
        )

    async def tiers(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        # A crawl writes the pages it reads to disk, and an eval measures whole readings.
        whole = current_job.get() in {"crawl", "eval"} or table_url(url)
        with keeping(None if whole else self._unfinished):
            return await self._tiers(url, options, deadline, retry_on_block)

    async def _tiers(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        retry_on_block: bool,
        data: bool = False,
    ) -> ScrapeResult:
        """`data`: a response said this is a data file, so the table reader takes it."""
        warnings: tuple[str, ...] = ()
        prefetched: RawResource | None = None
        refused: int | None = None  # the status of a plain request the site refused
        if data or looks_direct(url):
            with step("direct"):
                download = await fetch_table(
                    self.direct,
                    url,
                    current_focus.get(),
                    options,
                    request_deadline(deadline),
                    self.settings.cache,
                    slots=self._table_slots,
                    held=self._open_pages,
                    named=data,
                )
                if isinstance(download, Document):
                    return ScrapeResult(download)
                raw = download
                document = await asyncio.to_thread(
                    from_raw,
                    raw,
                    deadline=request_deadline(deadline),
                    first_page=options.first_page,
                )
            if retry_on_block:
                recovered = await self._browser_http.recover(document, raw, options, deadline)
                if recovered is not None:
                    raw, document = recovered.raw, recovered.document
                    warnings = tuple(
                        warning
                        for warning in document.diagnostics.warnings
                        if warning.startswith("browser_http")
                    )
            limited = (
                document is not None and document.block and document.block.kind == "rate_limited"
            )
            retry = (
                raw.status in {401, 403, 406}
                and retry_on_block
                and not limited
                and not asks_to_wait(raw.status, raw.headers.get("retry-after"), raw.headers)
            )
            if document is not None and not retry:
                return ScrapeResult(document, raw=raw)
            refused = raw.status if retry else None
        elif retry_on_block:
            try:
                public = await timed("plain", self._public_html.read(url, options, deadline))
            except DataFile:
                return await self._tiers(url, options, deadline, retry_on_block, data=True)
            if public is not None:
                if public.document is not None and not unfilled_plain_read(public.document):
                    return ScrapeResult(public.document, raw=public.raw)
                if public.raw.render_reusable:
                    prefetched = public.raw
        try:
            with render_of(url):
                return await until_reply(
                    self._rendered(url, options, deadline, retry_on_block, prefetched, warnings),
                    lambda result: result.document.ok,
                )
        except DataFile:
            if data:
                raise
            return await self._tiers(url, options, deadline, retry_on_block, data=True)
        except BodyTooLarge as exc:
            if (named := refused_download(url, refused, exc)) is exc:
                raise
            raise named from exc

    async def _rendered(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        retry_on_block: bool,
        prefetched: RawResource | None,
        warnings: tuple[str, ...],
    ) -> ScrapeResult:
        for attempt in range(2):
            try:
                result = await timed(
                    "render",
                    self.browser_reader.read(
                        url,
                        options,
                        deadline,
                        use_passes=retry_on_block and prefetched is None,
                        **({"prefetched": prefetched} if prefetched is not None else {}),
                    ),
                )
                if warnings:
                    result = replace(
                        result,
                        document=result.document.model_copy(
                            update={
                                "diagnostics": result.document.diagnostics.model_copy(
                                    update={
                                        "warnings": (
                                            *result.document.diagnostics.warnings,
                                            *warnings,
                                        )
                                    }
                                )
                            }
                        ),
                    )
                return result
            except Error as exc:
                if not browser_target_gone(str(exc)):
                    raise
                if attempt:
                    raise RuntimeError(BROWSER_CLOSED) from exc
                log.warning("Browser tab closed during scrape; retrying once on a fresh tab")
        raise RuntimeError("Unreachable browser retry state")

    async def adapt(self, url: str, options: ScrapeOptions, deadline: float) -> _Adapted | None:
        # An adapter must finish within the caller's deadline, including CPU parsing.
        seconds = min(request_deadline(deadline) - time.monotonic(), options.budget_s * 0.6)
        adapter_deadline = time.monotonic() + seconds

        async def browser_bytes(endpoint: str) -> RawResource:
            result = await self.browser_reader.read(endpoint, options, adapter_deadline)
            if result.raw is None:
                raise ValueError("Adapter JSON endpoint returned HTML or a block")
            return result.raw

        context = FetchContext(
            url,
            self.direct,
            self.gate,
            browser_bytes,
            self.settings,
            adapter_deadline,
            self.endpoints,
        )
        try:
            async with RequestBudget(
                seconds,
                exclude_queue=current_job.get() in {"crawl", "batch"}
                or bool((parent := current_budget.get()) and parent.exclude_queue),
            ):
                captured = await fetch_adapter(context, options)
                if captured is None:
                    return None
                document, captured = await captured.read(context, options)
                return _Adapted(ScrapeResult(document, adapter=captured), endpoint_failed=False)
        except AdapterEndpointError as exc:
            return await _adapter_endpoint_error(url, options, deadline, exc)
        except (HostCooldown, EgressUnavailable):
            raise
        except (ValueError, OSError, httpx.HTTPError, Error, TimeoutError) as exc:
            label = browser_error_label(exc)
            log.info("Public adapter failed (%s)", label)
            document = outcomes.error(
                url, str(exc).splitlines()[0] if str(exc) else "Adapter timeout"
            )
            # Timeouts, network errors and invalid payloads say nothing about the page itself.
            return _Adapted(
                ScrapeResult(document.model_copy(update={"tier": "adapter"})),
                endpoint_failed=True,
            )
