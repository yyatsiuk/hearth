"""Fetch ladder and the stable public Engine interface."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from functools import partial
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Error, Page, ProxySettings

from hearth.cache.store import SQLiteCache, deadline_limited_block
from hearth.changes.models import ChangesReport, Target
from hearth.config import Settings, paths
from hearth.connected_browser.after_check import MET_CHECK, BulkAfterCheck
from hearth.connected_browser.recent_checks import RecentChecks, recent_checks
from hearth.egress.bridge import ProxyBridge
from hearth.egress.context import (
    RouteTrace,
    current_trace,
    route_partition,
    route_scope,
    routing_active,
)
from hearth.egress.errors import EgressUnavailable, OriginRefused, origin_refusal, reader_phase
from hearth.egress.selection import selected_route_name
from hearth.engine.adapters import reddit
from hearth.engine.adapters.capture import AdapterCapture, native_view
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.errors import AdapterEndpointError
from hearth.engine.adapters.fetch import FetchContext
from hearth.engine.adapters.fetch import fetch as fetch_adapter
from hearth.engine.adapters.official_register import stale_cached_read
from hearth.engine.adapters.official_urls import target as official_target
from hearth.engine.adapters.official_view import SUMMARY_CHARS
from hearth.engine.archive import routes as recovery
from hearth.engine.browser.ad_hosts import listed_hosts
from hearth.engine.browser.ad_notice import ad_block_notice
from hearth.engine.browser.attachments import PendingAttachments
from hearth.engine.browser.diagrams import svg_labels
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.navigation_check import PendingCheck, navigate
from hearth.engine.browser.pass_use import PassUse
from hearth.engine.browser.passes import HOME_PASSES, PassStore
from hearth.engine.browser.queue import BrowserQueue
from hearth.engine.browser.settle import settle
from hearth.engine.browser.shots import capture_shots, render_shots
from hearth.engine.browser.tables import capture_table_rows
from hearth.engine.challenge.controller import (
    BrowserRecovery,
    failed_recovery,
    same_with_recovery,
    with_failed_recovery,
)
from hearth.engine.changes.read import BUDGET_S as CHANGES_BUDGET_S
from hearth.engine.changes.read import ChangesReader
from hearth.engine.detect.checks import archived_check, passable, with_unlock_hint
from hearth.engine.detect.verdict import REFUSAL_STEPS, network_kind, stale_page_verdict
from hearth.engine.direct import api_data
from hearth.engine.direct.client import BodyTooLarge, DirectClient, RawResource, looks_direct
from hearth.engine.direct.public_html_http import PublicHTMLHTTP, refused_public_http
from hearth.engine.direct.resources import from_raw
from hearth.engine.direct.served_html import read_served
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.checks import unfilled_plain_read
from hearth.engine.http_first.controller import HTTPFirst
from hearth.engine.http_first.stand_in import holds_less
from hearth.engine.impersonate.controller import BrowserHTTP
from hearth.engine.ladder.fallback import FallbackProvider, FallbackRouter
from hearth.engine.ladder.recent_failures import RecentFailures
from hearth.engine.ladder.refusal_exit import read_at_once
from hearth.engine.ladder.sibling_refusals import SiblingRefused, record_refusal, watching
from hearth.engine.ladder.signed_in import SignedIn, after_check, noted
from hearth.engine.ladder.still_loading import Late, in_time, read_as_it_stands, reserve_s
from hearth.engine.ladder.unresolved import unresolved_step
from hearth.engine.snapshot.page import PageSnapshot, capture
from hearth.engine.table.read import (
    fetch_table,
    needs_source,
    refused_download,
    size_failure,
    table_failure,
)
from hearth.engine.table.text import cached_workbook, downloaded_rows, has_rows, reusable_workbook
from hearth.engine.urls import clean_url
from hearth.engine.video import reader as video
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.output.warning_text import marked_incomplete
from hearth.policy.gate import PRIVATE_ADDRESS_GUIDANCE, PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.ports import Admission, DocumentCache, Gatekeeper
from hearth.reading.focus import PDF_SEARCH, current_focus, table_export, table_url
from hearth.reading.request_budget import (
    RequestBudget,
    check_host_pause,
    current_budget,
    request_deadline,
)
from hearth.reading.steps import finish_read, note_pacing, read_steps, step, timed
from hearth.reading.timing import ReadTiming, timeout_step, timing_scope
from hearth.registry import PageReadings, before_snapshot, observe_session
from hearth.request_context import (
    copies_allowed,
    copy_host_scope,
    current_job,
    glancing,
    original_redirect,
    standing_in,
)
from hearth.shopping import mark_remote_shopping

log = logging.getLogger(__name__)
# Time kept back from a copy route so the original result can still be returned.
RECOVERY_MARGIN_S = 0.5


async def _no_browser(url: str) -> RawResource:
    raise ValueError("Copy lookups are JSON APIs read directly, never through the browser")


@dataclass(frozen=True, slots=True)
class ScrapeResult:
    document: Document
    snapshot: PageSnapshot | None = None
    raw: RawResource | None = None
    adapter: AdapterCapture | None = None
    # The connected browser's note on a public result that stands (engine/ladder/signed_in.py).
    note: SignedIn | None = None
    # The public result a connected reading answered in place of; cached as on main.
    replaced: Document | None = None
    # An exceptional failure in the optional retry must leave the original verdict in place.
    stop_recovery: bool = False
    # Source for a row query or save from the cached workbook preview.
    workbook: bytes | None = None
    # The recovery advice is transient. Never store it as a new failure at this address.
    remembered_recovery: bool = False


def _view_input(result: ScrapeResult, doc: Document) -> bytes | None:
    if not doc.ok or doc.tier in {"fallback", "connected_browser"} or result.replaced is not None:
        return None
    # A workbook delivered by a page route needs its bytes for later row queries and saves.
    # Named data files already keep a separately admitted source in TableStore.
    if (
        result.raw
        and doc.meta.get("workbook") == "xlsx"
        and not table_url(doc.url)
        and reusable_workbook(result.raw)
    ):
        return result.raw.body
    if result.adapter and doc.meta.get("native_record"):
        return result.adapter.native_body
    if (
        doc.content_type == "pdf"
        and result.raw
        and (
            doc.meta.get(PDF_SEARCH) == "true"
            or (doc.meta.get("pdf_last_page") != doc.meta.get("pdf_pages"))
        )
    ):
        return result.raw.body
    return None


@dataclass(frozen=True, slots=True)
class _Adapted:
    result: ScrapeResult
    # True when the endpoint failed for its own reasons; the page itself may still be readable.
    endpoint_failed: bool


class Engine:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        cache: DocumentCache | None = None,
        gate: Gatekeeper | None = None,
        fallback: FallbackProvider | None = None,
        passes: PassStore | None = HOME_PASSES,
    ) -> None:
        self.settings = settings or Settings()
        # Cookies a person's passed check left behind (`hearth unlock`); None disables them.
        self.passes = PassUse(passes)
        # Unlock opens real Chrome on macOS; a pass from it does not fit a headless reader.
        self.unlock_available = (
            sys.platform == "darwin" and self.settings.browser.mode != "headless"
        )
        self.cache = cache if cache is not None else SQLiteCache(settings=self.settings.cache)
        self._owns_cache = cache is None
        self.gate = gate if gate is not None else PolicyGate(self.settings)
        self._checks = (
            recent_checks(self.gate) if isinstance(self.gate, PolicyGate) else RecentChecks()
        )
        # Timeouts and resets of an address, answered for two minutes (recent_failures.py).
        self._failures = RecentFailures()
        slots = asyncio.Semaphore(self.settings.browser.max_tabs)
        self._browser_queue = BrowserQueue()
        self._attachments = PendingAttachments()
        self.browser = ChromeManager(self.settings.browser, slots=slots)
        self.proxy_browser = ChromeManager(self.settings.browser, slots=slots, proxied=True)
        self.direct = DirectClient(self.gate)
        # Each table worker may use 256 MiB. A batch can name a hundred files.
        self._table_slots = asyncio.Semaphore(2)
        self._api_data = api_data.APIData(self.gate, self.passes)
        # One per daemon: an API that said it is out of quota is skipped for every page.
        self.endpoints = EndpointCooldown()
        self.changes_reader = ChangesReader()
        self._fallback = FallbackRouter(self.settings, self.gate, self.cache, fallback)
        self._recovery = BrowserRecovery(self.settings, self.gate, slots)
        self._browser_http = BrowserHTTP(self.settings, self.gate)
        self._public_html = PublicHTMLHTTP(self._browser_http, self.passes)
        # Plain HTTP for hosts whose pages read the same as in the browser ([http_first]).
        self.http_first = HTTPFirst(
            self.settings, self.gate, self._browser_http, self.passes, self._background_browser
        )

    @property
    def ad_hosts(self) -> frozenset[str]:
        """Each page gets the current list and keeps it for that navigation."""
        return listed_hosts() if self.settings.ad_blocking.enabled else frozenset()

    async def __aenter__(self) -> Engine:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        # Background comparisons may hold a browser page; stop them before the browser.
        await self.http_first.close()
        try:
            await self._attachments.close()
        finally:
            await self.browser.close()
            await self.proxy_browser.close()
            await self.direct.close()
            await self._api_data.close()
            await self._public_html.close()
            await self._fallback.close()
            if self._owns_cache and isinstance(self.cache, SQLiteCache):
                await self.cache.close()

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[None]:
        """Retain both owned browser pools until the surrounding operation ends."""
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(self.browser.operation())
            await stack.enter_async_context(self.proxy_browser.operation())
            yield

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        return (await self.scrape_with_artifact(url, options)).document

    async def changes(self, target: Target, since: date, changelogs: bool = True) -> ChangesReport:
        """Releases since a date from the registry and GitHub, with the adapters' cool-down."""
        context = FetchContext(
            target.label,
            self.direct,
            self.gate,
            _no_browser,
            self.settings,
            time.monotonic() + CHANGES_BUDGET_S,
            self.endpoints,
        )
        return await self.changes_reader.read(context, target, since, changelogs)

    async def scrape_with_artifact(
        self, url: str, options: ScrapeOptions | None = None
    ) -> ScrapeResult:
        started = time.monotonic()
        with read_steps() as steps:
            async with self.operation():
                result = await self._scrape_once(url, options)
                record_refusal(result.document)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return replace(result, document=finish_read(result.document, elapsed_ms, steps))

    async def _scrape_once(self, url: str, options: ScrapeOptions | None = None) -> ScrapeResult:
        options = options or ScrapeOptions()
        if isinstance(read := after_check.get(), BulkAfterCheck):
            read.in_ladder = True
        start = time.monotonic()
        # Bulk reads leave queued time out of a page's limit; an evidence call's reads end
        # with the call, on the wall clock (read_set.py).
        bulk = current_job.get() in {"crawl", "batch"} and standing_in.get() is None
        normalized = clean_url(url)
        if not normalized or not normalized.startswith(("http://", "https://")):
            return ScrapeResult(self._error(url, "Invalid HTTP(S) URL"))
        trace: RouteTrace | None = None
        route = "direct"
        budget = RequestBudget(
            options.budget_s, exclude_queue=bulk, ceiling_s=options.timeout_s or 120
        )
        try:
            async with budget:
                admission = await self.gate.allows(normalized)
                route = admission.egress
                if not admission.allowed:
                    raise PermissionError(admission.reason or "Denied by policy")
                with reader_phase("route_selection"):
                    route = await selected_route_name(self.gate, normalized)
                if original_redirect.get() is not None and route != "direct":
                    raise PermissionError("Original-public reads require a direct route")
                with route_scope(route, route_partition(self.gate)) as trace:
                    result = await self._read_admitted(
                        normalized, options, budget, start, admission, trace
                    )
                result = await self._project(result, budget.deadline)
            self._remember(normalized, result.document, options, budget.timing, trace.partition)
            note_pacing(budget.timing.host.seconds)
            return result
        except HostCooldown as pause:
            trace = trace or RouteTrace(route, "")
            return ScrapeResult(self._stamped(trace, pause.document(url), start))
        except Exception as exc:
            # All failures of reader machinery become values; CancelledError still propagates.
            # URLs and exception strings may contain private query parameters; log only the kind.
            message = str(exc).splitlines()[0] if str(exc) else "timeout"
            if (
                isinstance(exc, (TimeoutError, httpx.TimeoutException))
                or network_kind(message) == "timeout"
            ):
                message = budget.timing.describe_timeout(message if str(exc) else "Read timed out")
            elapsed_ms = int((time.monotonic() - start) * 1000)
            if isinstance(exc, EgressUnavailable):
                route = exc.route
                log.warning(
                    {
                        "operation": "diagnostic",
                        "event": "egress_unavailable",
                        "host": urlsplit(normalized).hostname,
                        "route": route,
                        "milliseconds": elapsed_ms,
                        **exc.diagnostics,
                    }
                )
            trace = trace or RouteTrace(route, route_partition(self.gate))
            trace.record(route)
            if not isinstance(exc, EgressUnavailable) and (refusal := origin_refusal(exc)):
                error = self._refused(url, refusal, elapsed_ms)
            else:
                # A PermissionError without an OS error number is hearth's own refusal.
                refused = isinstance(exc, PermissionError) and exc.errno is None
                error = self._error(
                    url, message, elapsed_ms=elapsed_ms, timing=budget.timing, refused=refused
                )
            if not isinstance(exc, EgressUnavailable):
                # The kind the caller is told: a refusal inside hearth is not logged as network.
                kind = error.block.kind if error.block else network_kind(message)
                log.warning("Scrape failed: kind=%s", kind)
            self._remember(normalized, error, options, budget.timing, trace.partition)
            note_pacing(budget.timing.host.seconds)
            return ScrapeResult(trace.stamp(error))

    async def _project(self, result: ScrapeResult, deadline: float) -> ScrapeResult:
        focus = current_focus.get()
        document = result.document
        if document.meta.get("workbook") and (focus or table_export.get()):
            body = result.raw.body if result.raw is not None else result.workbook
            if body is None:
                raise ValueError("The workbook download was unavailable for reading its rows")
            rows = await downloaded_rows(
                document,
                focus,
                deadline,
                self._table_slots,
                workbook=body,
                export=table_export.get(),
            )
            return replace(result, document=rows)
        if focus is None:
            return result
        if (
            result.adapter
            and result.document.meta.get("native_record")
            and (body := result.adapter.native_body) is not None
        ):
            doc = await asyncio.to_thread(native_view, result.document, body)
            return replace(result, document=doc)
        if has_rows(result.document):
            rows = await downloaded_rows(result.document, focus, deadline, self._table_slots)
            return replace(result, document=rows)
        return result

    def _remember(
        self,
        url: str,
        document: Document,
        options: ScrapeOptions,
        timing: ReadTiming,
        partition: str,
    ) -> None:
        # A read that ran out of time before it reached the site says nothing about it.
        if document.block and document.block.kind == "timeout" and not timing.site.started:
            return
        self._failures.remember(url, document, options, partition)

    async def _read_admitted(
        self,
        url: str,
        options: ScrapeOptions,
        budget: RequestBudget,
        started: float,
        admission: Admission,
        trace: RouteTrace,
    ) -> ScrapeResult:
        if original_redirect.get() is not None:
            with reader_phase("ordinary"):
                result = await self._original_page(url, options, budget.deadline)
            return replace(result, document=self._stamped(trace, result.document, started))
        if (remembered := self._failures.answer(url, options, trace.partition)) is not None:
            # This address timed out or reset moments ago: do not pay again.
            return ScrapeResult(self._stamped(trace, remembered, started))
        try:
            return await self._read_cached_or_live(url, options, budget, started, admission, trace)
        except SiblingRefused as stopped:
            answer = self._hint(stopped.answer, url, admission.retry_on_block)
            return ScrapeResult(self._stamped(trace, answer, started))

    async def _read_cached_or_live(
        self,
        url: str,
        options: ScrapeOptions,
        budget: RequestBudget,
        started: float,
        admission: Admission,
        trace: RouteTrace,
    ) -> ScrapeResult:
        retry_on_block = admission.retry_on_block
        requested_fallback = options.fallback
        options = await self._fallback.options(url, options)
        cache_options, cached = await self._lookup_cached(url, options)
        incomplete_copy = cached is not None and cached.ok and marked_incomplete(cached)
        recent_answer = None
        if (
            not options.fresh
            and retry_on_block
            and trace.primary == "direct"
            and current_job.get() in {"scrape", "batch"}
            and copies_allowed.get()
            and (not glancing.get() or isinstance(after_check.get(), BulkAfterCheck))
            and (recent := self._checks.get(url)) is not None
            and not await self.passes.newer_than(url, recent.checked_at)
        ):
            copy = (
                cached
                if admission.fallback
                and cached
                and cached.ok
                and clean_url(cached.url) == url
                and cached.meta.get("read_instead")
                else None
            )
            recent_answer = ScrapeResult(mark_remote_shopping(recent.answer(url, copy)))
            if not incomplete_copy:
                return recent_answer
        if (
            cached
            and retry_on_block
            and (passable(cached) or archived_check(cached))
            and await self.passes.newer_than(url, cached.fetched_at)
        ):
            cached = None  # the cached block predates a pass for this site; read with it
        cached, workbook = await cached_workbook(self.cache, self.gate, url, cache_options, cached)
        native = await self._cached_native(url, cache_options, cached)
        # A cache may coalesce fragments, but adapters can render distinct fragment views.
        if (
            cached
            and not stale_page_verdict(cached)
            and (native is not None or not stale_cached_read(cached, options))
            and (
                native is not None
                or SUMMARY_CHARS in cached.meta
                or not await needs_source(cached, url, self.settings.cache, self.gate)
            )
            and clean_url(cached.url) == url
            and await self._fallback.can_reuse(cached, options)
            and await self._recovery.can_reuse(cached, options)
            and await self._browser_http.can_reuse(cached, options)
            and (
                retry_on_block and await self._api_data.can_reuse(cached, options)
                if cached.meta.get("api_http") == "true"
                else await self._public_html.can_reuse(cached, options)
            )
            and await self.http_first.can_reuse(cached, options)
        ):
            tier = (
                cached.tier
                if cached.tier in {"fallback", "browser_recovery", "browser_http"}
                else "cache"
            )
            read = (
                await asyncio.to_thread(native_view, cached, native)
                if native is not None
                else cached
            )
            reused = ScrapeResult(
                mark_remote_shopping(read.model_copy(update={"cached": True, "tier": tier})),
                workbook=workbook,
            )
            if incomplete_copy:
                # The public copy already answered this URL. Even a configured second
                # reader or a refusal on a sibling URL must not interrupt its continuation.
                return reused
            if (
                cached.block
                and cached.block.kind == "rate_limited"
                and isinstance(self.gate, PolicyGate)
                and (pause := self.gate.cooldown_past(cached.final_url, budget.host_deadline))
            ):
                # Keep the original HTTP response and its age, with the current reset time.
                return ScrapeResult(pause.describe(reused.document))
            # A remembered block keeps the site from being asked again; the person's own
            # browser (a site he listed) and a copy ask elsewhere.
            self._retain_batch_refusal(reused.document, url, retry_on_block)
            async with watching(url, options) if not reused.document.ok else nullcontext():
                recovered = (
                    reused
                    if cached.tier == "fallback"
                    or (cached.block and cached.block.kind == "verification_widget")
                    else await self._signed_in_or_copy(
                        url, options, budget.deadline, reused, retry_on_block
                    )
                )
            if recovered.document is reused.document:
                # Neither answered: the remembered result stands, with the unlock step where
                # one applies.
                document = self._hint(reused.document, url, retry_on_block)
                return replace(reused, document=noted(document, recovered.note))
            result = recovered
        else:
            result = recent_answer or await self._page_or_copy(
                url, options, budget.deadline, retry_on_block, cache_options
            )
            if recent_answer is not None or result.remembered_recovery:
                return recent_answer or replace(
                    result, document=self._stamped(trace, result.document, started)
                )
        document = reddit.explain_block(result.document)
        if not result.stop_recovery and not refused_public_http(document):
            async with watching(url, options) if document.status == "blocked" else nullcontext():
                document = await timed(
                    "fallback",
                    self._fallback.recover(
                        document, options, budget.deadline, requested=requested_fallback
                    ),
                )
        document = mark_remote_shopping(self._stamped(trace, document, started))
        if document.ok and budget.timing.retained_document is not None:
            # Recovery produced a reading. If the deadline interrupts its cache write,
            # the batch returns that reading in place of the earlier refusal.
            budget.timing.retained_document = self._hint(document, url, retry_on_block)
        self._checks.clear_on_success(document)
        # A connected reader may have a setup or grant that the user can fix immediately.
        if (
            result.note is None
            and not document.cached
            and failed_recovery(document)
            and not deadline_limited_block(document)
        ):
            self._checks.remember(
                url, self._hint(document, url, retry_on_block), recovery=cache_options
            )
        # A glance can hold less than the page; the next scrape must read the page itself.
        # What a glance reads whole, by the route a scrape takes, is cached: a site API, a
        # file, a trusted host's plain reading (deep search and evidence calls alike).
        partial = glancing.get() and (holds_less(document) or budget.lost_optional)
        # A signed-in reading is never cached; the public result it answered for is, as it
        # would have been without it, so a repeat within the block's lifetime skips the check.
        remembered = (
            self._stamped(trace, reddit.explain_block(result.replaced), started)
            if result.replaced is not None
            else document
        )
        if (
            not options.screenshots
            and not partial
            and not remembered.cached
            and not remembered.meta.get("focused_read")
            and remembered.meta.get("workbook") != "session"
            and (not marked_incomplete(remembered) or (remembered.ok and result.replaced is None))
            and remembered.tier != "connected_browser"
        ):
            await timed("cache_write", self._store_read(url, options, remembered, result))
        document = noted(self._hint(document, url, retry_on_block), result.note)
        # The original blocked snapshot/raw input cannot replay provider Markdown.
        return (
            ScrapeResult(document)
            if document.tier == "fallback"
            else replace(result, document=document)
        )

    async def _lookup_cached(
        self, url: str, options: ScrapeOptions
    ) -> tuple[ScrapeOptions, Document | None]:
        # Screenshot files are written per read; a cached document would point at old images.
        reuse = not options.fresh and not options.screenshots
        cache_options = self._browser_http.options(self._recovery.options(options), url)
        cached = await timed("cache_read", self.cache.get(url, cache_options)) if reuse else None
        if cached is None and reuse and cache_options.browser_recovery:
            # A batch, evidence or deep-search read is taken with recovery off and cached
            # under that key. Its ok reading is what this read would get: recovery acts
            # only on a block (browser_recovery/controller.py).
            unrecovered = cache_options.model_copy(update={"browser_recovery": False})
            earlier = await timed("cache_read", self.cache.get(url, unrecovered))
            if earlier is not None and same_with_recovery(earlier):
                cached, cache_options = earlier, unrecovered
        if cached is not None and failed_recovery(cached) and self._checks.recorded_recovery(url):
            # The origin record below owns this failure. A later success on another URL
            # clears it too; an old blocked row in SQLite must not resurrect it.
            cached = None
        # A redirect may now be denied. Serving stored bytes needs no DNS answer.
        if cached and cached.final_url != url:
            destination = await self.gate.allows(cached.final_url)
            if not destination.allowed and not destination.dns_unavailable:
                cached = None
        return cache_options, cached

    async def _recent_recovery(
        self,
        url: str,
        options: ScrapeOptions,
        retry_on_block: bool,
        *,
        refused: Document | None = None,
    ) -> Document | None:
        if not retry_on_block or not options.browser_recovery or options.screenshots:
            return None
        match = self._checks.failed_recovery(url, options, self.gate, refused=refused)
        if match is None:
            return None
        answer, checked_at = match
        return None if await self.passes.newer_than(url, checked_at) else answer

    async def _cached_native(
        self, url: str, options: ScrapeOptions, doc: Document | None
    ) -> bytes | None:
        if (
            doc
            and doc.meta.get("native_record")
            and current_focus.get()
            and isinstance(self.cache, SQLiteCache)
        ):
            source = await self.cache.input_for(url, options, doc)
            return source[0] if source else None
        return None

    async def _store_read(
        self, url: str, options: ScrapeOptions, doc: Document, result: ScrapeResult
    ) -> None:
        stored_options = self._browser_http.options(self._recovery.options(options), url)
        if isinstance(self.cache, SQLiteCache):
            await self.cache.put(url, stored_options, doc, source=_view_input(result, doc))
        else:
            await self.cache.put(url, stored_options, doc)

    async def _original_page(
        self, url: str, options: ScrapeOptions, deadline: float
    ) -> ScrapeResult:
        # The tested vehicle recall adapter makes a single anonymous direct API GET.
        # Generic adapters can make several requests and some use credentials.
        record = official_target(url)
        if record is not None and record.kind == "vehicle":
            if await selected_route_name(self.gate, record.endpoint) != "direct":
                raise PermissionError("Original-public reads require a direct route")
            adapted = await self._adapter(url, options, deadline)
            if adapted is not None:
                return adapted.result
            raise ValueError("The public recall adapter returned no response")
        return await self._browser_scrape(url, options, deadline)

    async def _page_or_copy(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        retry_on_block: bool,
        cache_options: ScrapeOptions,
    ) -> ScrapeResult:
        """The ladder, then an open or archived copy when the page is blocked or gone."""
        if (failure := await self._recent_recovery(url, cache_options, retry_on_block)) is not None:
            return ScrapeResult(failure, remembered_recovery=True)
        try:
            async with watching(url, options):
                with reader_phase("ordinary"):
                    result = await self._ladder(url, options, deadline, retry_on_block)
        except (HostCooldown, EgressUnavailable, SiblingRefused, asyncio.CancelledError):
            raise
        except Exception as exc:
            # A host that no longer resolves is a gone page; other failures stay errors.
            message = str(exc).splitlines()[0] if str(exc) else "timeout"
            failed = ScrapeResult(self._error(url, message))
            if network_kind(message) != "dns":
                # The person's own browser may answer where the site ended this reader's
                # connection; connected_browser/after_check.py decides which failures.
                answered = await timed(
                    "owner", self._signed_in(url, options, deadline, failed, retry_on_block)
                )
                if answered.replaced is not None:
                    return answered
                raise
            recovered = await timed("copy", self._recover(url, options, deadline, failed))
            if recovered is failed:
                raise
            return recovered
        self._retain_batch_refusal(result.document, url, retry_on_block)
        if result.document.status == "blocked" and result.document.block:
            public = self._hint(reddit.explain_block(result.document), url, retry_on_block)
            failure = await self._recent_recovery(
                url, cache_options, retry_on_block, refused=public
            )
            if failure is not None:
                return replace(result, document=failure, remembered_recovery=True)
            # An interactive puzzle is a terminal observation. Leave every control untouched.
            if result.document.block.kind == "verification_widget":
                return replace(result, stop_recovery=True)
        async with watching(url, options) if not result.document.ok else nullcontext():
            return await self._after_public(url, options, deadline, result, retry_on_block)

    async def _after_public(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        result: ScrapeResult,
        retry_on_block: bool,
    ) -> ScrapeResult:
        # A site the person listed for his own browser goes there first. Recovery needs no
        # person, but he listed the site because the public readers fail on it, and trying
        # recovery first cost about 7 s of each Amazon read before the connected read began
        # (2026-11-20). An unlisted site, or a profile that is not connected, goes on as before.
        result = await timed(
            "owner", self._signed_in(url, options, deadline, result, retry_on_block)
        )
        if result.replaced is not None or result.document.ok:
            return result
        # A public HTTP refusal ends the public reader's reads of the origin. An independent
        # copy can still answer.
        if not refused_public_http(result.document):
            result = await timed("recovery", self._recover_browser(result, options, deadline))
            if result.stop_recovery or result.document.ok:
                return result
        copied = await timed("copy", self._recover(url, options, deadline, result))
        return result if copied is result else replace(copied, note=result.note)

    async def _signed_in_or_copy(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        failed: ScrapeResult,
        retry_on_block: bool,
    ) -> ScrapeResult:
        """For a remembered block: the person's own browser for a site he listed; then (or
        when it does not answer) an open or archived copy. The site is not asked again, so
        browser recovery has no part here."""
        checked = await timed(
            "owner", self._signed_in(url, options, deadline, failed, retry_on_block)
        )
        if checked.replaced is not None:
            return checked
        copied = await timed("copy", self._recover(url, options, deadline, failed))
        # Only a copy answers here; anything else leaves the remembered result as it was.
        return replace(copied, note=checked.note) if copied.document.ok else checked

    async def _signed_in(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        failed: ScrapeResult,
        retry_on_block: bool,
    ) -> ScrapeResult:
        read = after_check.get()
        # Only the caller's single scrape or an opted-in bulk page may use the profile.
        bulk = isinstance(read, BulkAfterCheck)
        if (
            read is None
            or not retry_on_block
            or current_job.get() != ("batch" if bulk else "scrape")
            or (glancing.get() and (not bulk or standing_in.get() is None))
            or (not bulk and standing_in.get() is not None)
            or not copies_allowed.get()
        ):
            return failed
        outcome = await read(url, options, failed.document, deadline)
        if outcome is None:
            return failed
        if outcome.warning == MET_CHECK:
            self._checks.remember(url, failed.document)
            record_refusal(failed.document)
        if outcome.document is None:
            return replace(failed, note=outcome)
        attempts = failed.document.diagnostics.attempts + outcome.document.diagnostics.attempts
        answered = outcome.document.model_copy(
            update={
                "diagnostics": outcome.document.diagnostics.model_copy(
                    update={"attempts": attempts}
                )
            }
        )
        # Its snapshot is the person's page and is not replayed or cached.
        return ScrapeResult(answered, replaced=failed.document)

    async def _recover_browser(
        self, result: ScrapeResult, options: ScrapeOptions, deadline: float
    ) -> ScrapeResult:
        document = result.document
        original_block = document.block.kind if document.block else None
        try:
            with reader_phase("browser_recovery", original_block):
                recovered = await self._recovery.recover(
                    document, options, deadline, keep_s=self._copy_time(document)
                )
        except Exception as error:
            egress = error if isinstance(error, EgressUnavailable) else None
            details = egress.diagnostics if egress else {}
            log.warning(
                {
                    "operation": "diagnostic",
                    "event": "egress_unavailable" if egress else "browser_recovery_failed",
                    "reader_phase": "browser_recovery",
                    "host": urlsplit(document.url).hostname,
                    "route": egress.route if egress else None,
                    "cause": type(error).__name__,
                    "original_block": original_block,
                    "retained_original": True,
                    **details,
                }
            )
            preserved = with_failed_recovery(
                document,
                {
                    "recovery_failure_phase": str(details.get("inspection_phase", "attempt")),
                    "recovery_inspection_error_class": type(error).__name__,
                },
            )
            return replace(result, document=preserved, stop_recovery=True)
        if recovered is None:
            return result
        if recovered.retained_original:
            return replace(result, document=recovered.document)
        return ScrapeResult(recovered.document, snapshot=recovered.snapshot)

    def _copy_time(self, failed: Document) -> float:
        """The time a copy route needs after the recovery browser, when one can follow.

        A refusal is certain and a copy is cheap: a Broadway Direct read spent its recovery's
        whole limit on a check that never cleared and had no time left for one (2026-11-26).
        """
        settings = self.settings.recovery
        if (
            current_job.get() in {"crawl", "eval"}
            or not copies_allowed.get()
            or not recovery.eligible(failed, settings)
            or not recovery.secret_free(failed.url)
        ):
            return 0.0
        return settings.min_time_s + RECOVERY_MARGIN_S

    async def _recover(
        self, url: str, options: ScrapeOptions, deadline: float, failed: ScrapeResult
    ) -> ScrapeResult:
        """Read an open or archived copy instead; any failure of the route keeps `failed`."""
        settings = self.settings.recovery
        # A crawl mirrors the live site and an eval measures the reader: copies mislead both.
        # A deep search reads pages only to order them, within seconds, and marks them.
        if (
            current_job.get() in {"crawl", "eval"}
            or not copies_allowed.get()
            or not recovery.eligible(failed.document, settings)
        ):
            return failed
        admission = await self.gate.allows(url)
        # A host rule against second attempts or fallbacks covers copies from elsewhere too.
        if not (admission.allowed and admission.retry_on_block and admission.fallback):
            return failed
        if not await self._may_disclose(url, failed.document):
            return failed
        # One budget: a copy is read inside the read's own deadline, and not started when
        # too little of it is left (docs/DESIGN.md section 5, One budget).
        ends = request_deadline(deadline) - RECOVERY_MARGIN_S
        if ends - time.monotonic() < settings.min_time_s:
            return replace(failed, document=recovery.skipped(failed.document))
        context = FetchContext(
            url, self.direct, self.gate, _no_browser, self.settings, ends, self.endpoints
        )

        async def lookup(endpoint: str) -> bytes:
            return (await context.fetch(endpoint)).body

        async def read(copy_url: str) -> Document:
            verdict = await self.gate.allows(copy_url)
            if not verdict.allowed:
                raise PermissionError(verdict.reason or "Denied by policy")
            return (await self._ladder(copy_url, options, ends, False)).document

        refused_urls = (
            (url, failed.document.final_url) if refused_public_http(failed.document) else ()
        )
        excluded_hosts = frozenset(
            host.rstrip(".").removeprefix("www.")
            for origin in refused_urls
            if (host := urlsplit(origin).hostname)
        )
        try:
            with copy_host_scope(excluded_hosts):
                async with asyncio.timeout_at(ends):
                    found = await recovery.recover(url, failed.document, lookup, read, settings)
        except TimeoutError:
            log.info("No copy was read before the deadline")
            return failed
        # The copy's snapshot cannot replay as the original page, so no artifacts travel.
        return failed if found is None else ScrapeResult(found)

    async def _may_disclose(self, url: str, failed: Document) -> bool:
        """Whether `url` may be sent to OpenAlex or the Internet Archive.

        The same rule as the paid fallback: only public addresses, judged by the production
        gate (a test double without that judgement never discloses). A host that no longer
        resolves cannot be shown public, so its name must be one the public web could hold.
        """
        if not recovery.secret_free(url):
            return False
        judge = getattr(self.gate, "allows_fallback", None)
        if judge is None:
            return False
        if recovery.gone_by_dns(failed):
            return recovery.public_name(urlsplit(url).hostname or "")
        # A redirect target can impose a stricter disclosure policy than the requested URL.
        if (
            refused_public_http(failed)
            and failed.final_url != url
            and (
                not recovery.secret_free(failed.final_url)
                or not (await judge(failed.final_url)).allowed
            )
        ):
            return False
        verdict: Admission = await judge(url)
        return verdict.allowed

    async def _ladder(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        if video.handles(url):
            return ScrapeResult(await timed("video", video.read(url, self.gate, deadline)))
        adapted = await timed("adapter", self._adapter(url, options, deadline))
        if adapted is None and retry_on_block and api_data.eligible(url, options):
            data = await timed("plain", self._api_data.read(url, options, deadline))
            if data is not None and data.document is not None:
                if (slot := standing_in.get()) is not None:
                    slot.declined()
                return ScrapeResult(data.document, raw=data.raw)
        if adapted is None and retry_on_block:
            # The page itself: a copy is read with retry_on_block=False (`_recover`), an
            # adapter URL never gets here, and a host rule against second attempts keeps
            # the page on the browser alone.
            return await self.http_first.read(
                url,
                options,
                deadline,
                lambda: self._page_tiers(url, options, deadline, retry_on_block),
                lambda document, raw: ScrapeResult(document, raw=raw),
            )
        if adapted is None:
            return await self._page_tiers(url, options, deadline, retry_on_block)
        if not adapted.endpoint_failed:
            return adapted.result
        return await self._after_endpoint_failure(
            url, options, deadline, retry_on_block, adapted.result
        )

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
            result = await self._page_tiers(url, options, deadline, retry_on_block)
        except (HostCooldown, EgressUnavailable, asyncio.CancelledError):
            raise
        except Exception as exc:
            # The endpoint's reason (quota, outage) is the more accurate report than ours.
            log.info("Page read after an adapter endpoint failure failed (%s)", type(exc).__name__)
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

    async def _page_tiers(
        self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
    ) -> ScrapeResult:
        warnings: tuple[str, ...] = ()
        prefetched: RawResource | None = None
        refused: int | None = None  # the status of a plain request the site refused
        if looks_direct(url):
            with step("direct"):
                download = await fetch_table(
                    self.direct,
                    url,
                    current_focus.get(),
                    options,
                    request_deadline(deadline),
                    self.settings.cache,
                    slots=self._table_slots,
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
                and "retry-after" not in raw.headers
            )
            if document is not None and not retry:
                return ScrapeResult(document, raw=raw)
            refused = raw.status if retry else None
        elif retry_on_block:
            public = await timed("plain", self._public_html.read(url, options, deadline))
            if public is not None:
                if public.document is not None and not unfilled_plain_read(public.document):
                    return ScrapeResult(public.document, raw=public.raw)
                if public.raw.render_reusable:
                    prefetched = public.raw
        try:
            return await self._rendered(
                url, options, deadline, retry_on_block, prefetched, warnings
            )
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
                    self._browser_scrape(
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
                if attempt or not any(
                    word in str(exc).lower() for word in ("has been closed", "crashed")
                ):
                    raise
                log.warning("Browser closed during scrape; relaunching once")
        raise RuntimeError("Unreachable browser retry state")

    async def _adapter(self, url: str, options: ScrapeOptions, deadline: float) -> _Adapted | None:
        # An adapter must finish within the caller's deadline, including CPU parsing.
        seconds = min(request_deadline(deadline) - time.monotonic(), options.budget_s * 0.6)
        adapter_deadline = time.monotonic() + seconds

        async def browser_bytes(endpoint: str) -> RawResource:
            result = await self._browser_scrape(endpoint, options, adapter_deadline)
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
                seconds, exclude_queue=current_job.get() in {"crawl", "batch"}
            ):
                captured = await fetch_adapter(context, options)
                if captured is None:
                    return None
                document, captured = await captured.read(context, options)
                return _Adapted(ScrapeResult(document, adapter=captured), endpoint_failed=False)
        except AdapterEndpointError as exc:
            failed_document = await asyncio.to_thread(
                from_raw,
                exc.resource,
                deadline=request_deadline(deadline),
                first_page=options.first_page,
            )
            if failed_document is None or failed_document.status == "ok":
                failed_document = self._error(url, str(exc))
            if exc.quota and failed_document.block:
                block = failed_document.block.model_copy(update={"suggestion": exc.quota})
                failed_document = failed_document.model_copy(update={"block": block})
            result = ScrapeResult(
                failed_document.model_copy(
                    update={"url": url, "final_url": url, "tier": "adapter"}
                ),
                raw=exc.resource,
            )
            # 404/410 is the site's answer about the page (detect.py: not_found); any other
            # status is about the endpoint (quota, outage, refusal), so the page is still read.
            return _Adapted(result, endpoint_failed=exc.resource.status not in {404, 410})
        except (HostCooldown, EgressUnavailable):
            raise
        except (ValueError, OSError, httpx.HTTPError, Error, TimeoutError) as exc:
            log.info("Public adapter failed (%s)", type(exc).__name__)
            document = self._error(url, str(exc).splitlines()[0] if str(exc) else "Adapter timeout")
            # Timeouts, network errors and invalid payloads say nothing about the page itself.
            return _Adapted(
                ScrapeResult(document.model_copy(update={"tier": "adapter"})),
                endpoint_failed=True,
            )

    async def _browser_scrape(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        *,
        use_passes: bool = False,
        prefetched: RawResource | None = None,
    ) -> ScrapeResult:
        # Before reserving Chrome, check the navigation that would contact this host.
        # A prefetched response is already in hand; any subsequent hop checks at dispatch.
        if prefetched is None:
            check_host_pause(self.gate, url, deadline)
        attempt = partial(
            self._browser_attempt,
            url,
            options,
            deadline,
            use_passes=use_passes,
            prefetched=prefetched,
        )
        result = await attempt(ad_hosts=self.ad_hosts)
        if original_redirect.get() is not None or ad_block_notice(result.document) is None:
            return result
        # The page answered its refused ads by withholding its text: that thin reading is a
        # wall, not the page. Read it once more with every request, within the same deadline;
        # that reading is the reply (docs/DESIGN.md section 5, Ad hosts).
        log.info("Ad-block notice instead of the page; reading it again with ads")
        retried = await attempt(ad_hosts=frozenset())
        document = retried.document.model_copy(
            update={"meta": {**retried.document.meta, "ad_block_notice": "read again with ads"}}
        )
        return replace(retried, document=document)

    async def _browser_attempt(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        *,
        use_passes: bool,
        prefetched: RawResource | None,
        ad_hosts: frozenset[str],
    ) -> ScrapeResult:
        budget = current_budget.get()
        host = (urlsplit(url).hostname or "").rstrip(".")
        paced = bool(host and current_job.get() == "batch" and prefetched is None)
        async with (
            self._browser_queue.turn(host) if paced else nullcontext() as release_turn,
            self._browser_page() as (page, proxy, manager),
            BrowserFetch(
                page,
                self.gate,
                url,
                budget=budget,
                proxy=proxy,
                abort=partial(manager.abort, page.context.browser),
                attachments=self._attachments,
                prefetched=prefetched,
                ad_hosts=ad_hosts,
                release_turn=release_turn,
            ) as reader,
        ):
            # A pass was made from this machine's own address in real Chrome; a relayed or
            # headless read would present it from elsewhere, so it is never sent there.
            if use_passes and proxy is None and self.unlock_available:
                used = await self.passes.apply(page.context, url)
            else:
                used = ()
            observed = (
                observe_session(reader.session, url)
                if not used and original_redirect.get() is None
                else None
            )
            result = await self._read_page(
                page, reader, url, options, deadline, public=not used, observed=observed
            )
            block = result.document.block
            if block and block.kind == "not_rendered":
                # An exception elsewhere on a readable page does not invalidate the reading.
                errors = await page.page_errors(filter="since-navigation")
                if errors and (message := " ".join(str(errors[0]).split())[:240]):
                    block = block.model_copy(
                        update={"evidence": f"{block.evidence} Page script: {message}"}
                    )
                    result = replace(
                        result, document=result.document.model_copy(update={"block": block})
                    )
            if observed and result.snapshot:
                document = await observed.enrich(
                    result.document, result.snapshot, request_deadline(deadline)
                )
                result = replace(result, document=document)
            if (
                prefetched
                and reader.rendered_prefetch
                and result.document.final_url == prefetched.final_url
            ):
                document = result.document.model_copy(
                    update={
                        "meta": {
                            **result.document.meta,
                            "html_source": "http_rendered",
                            "public_http": "true",
                        }
                    }
                )
                result = replace(result, document=document, raw=prefetched if document.ok else None)
            if used:
                settled = await self.passes.settle(page.context, used, url, result.document)
                result = replace(result, document=settled)
            return result

    async def _read_page(  # noqa: PLR0912, PLR0915 - ordered navigation, capture, checks
        self,
        page: Page,
        reader: BrowserFetch,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        *,
        public: bool,
        observed: PageReadings | None,
    ) -> ScrapeResult:
        budget = current_budget.get()
        navigation_start = budget.active_s if budget else time.monotonic()
        response = None
        # Kept back to capture the page as it stands when its time runs out (still_loading.py).
        reserve = reserve_s(options.budget_s)
        try:
            timeout_ms = (
                0
                if budget and budget.exclude_queue
                else max(1, (request_deadline(deadline) - time.monotonic()) * 1000)
            )
            response = await in_time(
                navigate(page, reader, url, options, timeout_ms),
                lambda: request_deadline(deadline),
                reserve,
            )
        except Late:
            return await self._as_it_stands(page, reader, url, options, deadline, navigation_start)
        except Error as exc:
            if failure := (
                reader.failure or reader.connection_refusal(exc) or reader.client_block(exc)
            ):
                raise failure from exc
            if reader.raw is None:
                raise
        reader.navigation_done()
        navigation_ms = int(
            ((budget.active_s if budget else time.monotonic()) - navigation_start) * 1000
        )
        if isinstance(response, PendingCheck):
            return ScrapeResult(response.observed(reader, navigation_ms), response.snapshot)
        if reader.raw:
            document = reader.original_refusal() or await asyncio.to_thread(
                from_raw,
                reader.raw,
                deadline=request_deadline(deadline),
                first_page=options.first_page,
            )
            if document is not None:
                reader.observe(document)
                if not public and document.meta.get("workbook"):
                    # Use the bytes in this call only when the browser carried a pass.
                    document = document.model_copy(
                        update={"meta": {**document.meta, "workbook": "session"}}
                    )
                return ScrapeResult(document.model_copy(update={"tier": "browser"}), raw=reader.raw)
            raise ValueError("HTML attachment cannot be rendered without a page navigation")
        if (refusal := await read_at_once(page, reader, url, response, options)) is not None:
            # The response is itself the refusal: nothing to wait out (refusal_exit.py).
            return ScrapeResult(refusal.observed(reader, navigation_ms), refusal.snapshot)
        for attempt in range(2):
            try:
                settled = await timed(
                    "settling",
                    settle(
                        page,
                        self.settings.settle,
                        # Leave time to capture the observed shell if it stays pending.
                        deadline=max(time.monotonic(), request_deadline(deadline) - reserve),
                        wait_for=options.wait_for,
                        mode=options.mode,
                        glance=glancing.get(),
                        data_pending=reader.data_pending,
                    ),
                )
                if original_redirect.get() is None:
                    await before_snapshot(
                        page, url, request_deadline(deadline), public=public, observed=observed
                    )
                snapshot_start = time.monotonic()
                remaining_ms = (request_deadline(deadline) - time.monotonic()) * 1000
                diagrams = await svg_labels(page, page.url, remaining_ms / 4)
                snapshot = await capture(
                    page,
                    url,
                    response,
                    seen_visible=settled.visible_nodes,
                    observed_articles=settled.articles,
                    numbers=settled.numbers,
                    diagrams=diagrams,
                )
                snapshot = await capture_table_rows(
                    page,
                    snapshot,
                    self.settings.settle,
                    request_deadline(deadline),
                    enabled=public and not glancing.get(),
                )
                snapshot_ms = int((time.monotonic() - snapshot_start) * 1000)
                break
            except Error as exc:
                # A client-side navigation can replace the DOM during settling (CSDN eval).
                if attempt or "Execution context was destroyed" not in str(exc):
                    raise
                log.debug("Document navigated while settling; observing the replacement")
                await page.wait_for_load_state(
                    "domcontentloaded",
                    timeout=max(1, (request_deadline(deadline) - time.monotonic()) * 1000),
                )
        if reader.failure:
            raise reader.failure
        if reader.response:
            snapshot = await asyncio.to_thread(
                replace, snapshot, http_status=reader.response[0], headers=reader.response[1]
            )
        extraction_start = time.monotonic()
        document = await asyncio.to_thread(
            from_snapshot,
            snapshot,
            options,
            settled.elapsed_ms - settled.scroll_ms,
            page_hooks=public,
        )
        extraction_ms = int((time.monotonic() - extraction_start) * 1000)
        document = document.model_copy(
            update={
                "meta": {**document.meta, **reader.ad_block.meta()},
                "diagnostics": document.diagnostics.model_copy(
                    update={
                        "navigation_ms": navigation_ms,
                        "scroll_ms": settled.scroll_ms,
                        "snapshot_ms": snapshot_ms,
                        "extraction_ms": extraction_ms,
                        "closed_child_targets": reader.closed_child_targets,
                        "connected_ip_version": reader.connected_ip_version,
                        "warnings": document.diagnostics.warnings
                        + (("virtualized_content_limit",) if settled.articles.truncated else ())
                        + settled.growth.warnings(document.stats.words),
                    }
                ),
            }
        )
        # The page's scripts drew an error screen over a response that held the page
        # (article-medium-airbnb): read that response (served_html.py).
        # Chrome already holds the body; 3 s bounds a renderer that does not answer.
        seconds = min(3.0, request_deadline(deadline) - time.monotonic() - 0.5)
        served = (
            await read_served(response, snapshot, document, options, seconds)
            if response is not None and original_redirect.get() is None
            else None
        )
        if served is not None:
            document = served[0]
        if options.screenshots:
            budget_s = (request_deadline(deadline) - time.monotonic()) / 2
            shots = await capture_shots(page, url, paths().home, budget_s)
            document = document.model_copy(
                update={"markdown": document.markdown + render_shots(shots)}
            )
        reader.observe(document)
        return ScrapeResult(document, snapshot, raw=served[1] if served else None)

    @staticmethod
    async def _as_it_stands(
        page: Page,
        reader: BrowserFetch,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        navigation_start: float,
    ) -> ScrapeResult:
        """The deadline nears and the page is still loading: read it as it is now."""
        reader.navigation_done()
        budget = current_budget.get()
        navigation_ms = int(
            ((budget.active_s if budget else time.monotonic()) - navigation_start) * 1000
        )
        document, snapshot = await read_as_it_stands(
            page, reader, url, options, lambda: request_deadline(deadline)
        )
        # It did not finish in time: its host is paced as after a timeout.
        reader.ran_out_of_time()
        diagnostics = document.diagnostics.model_copy(update={"navigation_ms": navigation_ms})
        return ScrapeResult(document.model_copy(update={"diagnostics": diagnostics}), snapshot)

    async def _background_browser(self, url: str, options: ScrapeOptions) -> Document:
        """A browser read outside any request: an HTTP-first spot check."""
        async with (
            self.operation(),
            RequestBudget(options.budget_s, exclude_queue=False) as budget,
        ):
            return (await self._browser_scrape(url, options, budget.deadline)).document

    @asynccontextmanager
    async def _browser_page(
        self,
    ) -> AsyncIterator[tuple[Page, ProxyBridge | None, ChromeManager]]:
        if original_redirect.get() is None and routing_active(self.gate):
            async with ProxyBridge(self.gate) as bridge:
                config = bridge.proxy
                proxy = ProxySettings(
                    server=config["server"],
                    username=config["username"],
                    password=config["password"],
                    bypass=config["bypass"],
                )
                async with self.proxy_browser.page(proxy=proxy) as page:
                    yield page, bridge, self.proxy_browser
        else:
            async with self.browser.page() as page:
                yield page, None, self.browser

    @staticmethod
    def _stamped(trace: RouteTrace, document: Document, started: float) -> Document:
        stamped = trace.stamp(document)
        # A connected reading went through the person's Chrome; the public reader's routes
        # stay listed beside it.
        egress = (
            "connected_browser"
            if document.tier == "connected_browser"
            else stamped.diagnostics.egress
        )
        return stamped.model_copy(
            update={
                "diagnostics": stamped.diagnostics.model_copy(
                    update={"egress": egress, "total_ms": int((time.monotonic() - started) * 1000)}
                )
            }
        )

    def _retain_batch_refusal(self, document: Document, url: str, retry_on_block: bool) -> None:
        timing = timing_scope.get()
        if document.status == "blocked" and timing and timing.retain_refusal:
            if trace := current_trace.get():
                document = trace.stamp(document)
            timing.retain_refusal(self._hint(document, url, retry_on_block))

    def _hint(self, document: Document, url: str, retry_on_block: bool) -> Document:
        # Added at read time, never cached: host policy can forbid unlock after a block.
        if not retry_on_block or not self.unlock_available:
            return document
        return with_unlock_hint(document, url)

    @staticmethod
    def _refused(url: str, error: OriginRefused, elapsed_ms: int = 0) -> Document:
        return Document(
            url=url,
            final_url=url,
            status="blocked",
            fetched_at=datetime.now(UTC),
            diagnostics=Diagnostics(total_ms=elapsed_ms),
            block=BlockInfo(
                kind=error.kind,
                evidence=str(error),
                suggestion=(
                    # Chrome had already tried twice; it is remembered (recent_failures.py).
                    "The site reset the connection on each try; use another source. An "
                    "immediate retry answers from memory for two minutes; fresh=true asks again."
                    if error.kind == "connection_reset"
                    else "Try the original URL again later."
                ),
            ),
        )

    @staticmethod
    def _error(
        url: str,
        error: str,
        *,
        elapsed_ms: int = 0,
        timing: ReadTiming | None = None,
        refused: bool = False,
    ) -> Document:
        failure = table_failure(url, error) or size_failure(error)
        kind = failure.kind if failure else network_kind(error)
        if refused and kind == "network":
            kind = "policy_refused"
        return Document(
            url=url,
            final_url=url,
            status="error",
            error=error,
            fetched_at=datetime.now(UTC),
            diagnostics=Diagnostics(total_ms=elapsed_ms),
            block=failure
            or BlockInfo(
                kind=kind,
                evidence=error,
                suggestion=PRIVATE_ADDRESS_GUIDANCE
                if kind == "private_address"
                else (
                    timeout_step(timing, remembered=bool(timing and timing.site.started))
                    if kind == "timeout"
                    else unresolved_step(url)
                    if kind == "dns"
                    else REFUSAL_STEPS.get(kind, "Check the URL and network connection.")
                ),
            ),
        )
