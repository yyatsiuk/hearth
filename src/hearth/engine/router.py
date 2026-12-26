"""Fetch ladder and the stable public Engine interface."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from datetime import date
from urllib.parse import urlsplit

import httpx

from hearth.cache.open_pages import OpenPages
from hearth.cache.recovery import recovery_independent
from hearth.cache.store import SQLiteCache, deadline_limited_block
from hearth.changes.models import ChangesReport, Target
from hearth.config import Settings
from hearth.egress.context import (
    RouteTrace,
    route_partition,
    route_scope,
)
from hearth.egress.errors import (
    EgressUnavailable,
    network_kind,
    origin_refusal,
    reader_phase,
)
from hearth.egress.selection import selected_route_name
from hearth.engine.adapters import reddit
from hearth.engine.adapters.capture import native_view
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.fetch import FetchContext, no_browser
from hearth.engine.adapters.fetch import handles as adapter_handles
from hearth.engine.adapters.official_register import stale_cached_read
from hearth.engine.adapters.official_view import SUMMARY_CHARS
from hearth.engine.archive.reader import CopyReader
from hearth.engine.browser.attachments import PendingAttachments
from hearth.engine.browser.chrome import runs_hidden
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.pass_use import PassUse
from hearth.engine.browser.passes import HOME_PASSES, PassStore
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.challenge.controller import BrowserRecovery, failed_recovery
from hearth.engine.changes.read import BUDGET_S as CHANGES_BUDGET_S
from hearth.engine.changes.read import ChangesReader
from hearth.engine.detect.checks import archived_check, passable
from hearth.engine.detect.verdict import stale_page_verdict
from hearth.engine.direct import api_data
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.direct.public_html_http import PublicHTMLHTTP, refused_public_http
from hearth.engine.direct.unfinished import UnfinishedFiles
from hearth.engine.http_first.ahead import NOT_ASKED, Ahead
from hearth.engine.http_first.controller import HTTPFirst
from hearth.engine.http_first.stand_in import holds_less
from hearth.engine.impersonate.controller import BrowserHTTP
from hearth.engine.ladder import outcomes
from hearth.engine.ladder.cold_reads import APART, ColdReads, Place, cold_key
from hearth.engine.ladder.fallback import FallbackProvider, FallbackRouter
from hearth.engine.ladder.finishing_reads import FinishingReads
from hearth.engine.ladder.open_reads import may_hold_open, may_store, open_input, view_input
from hearth.engine.ladder.page_recovery import PageRecovery
from hearth.engine.ladder.public import PublicLadder
from hearth.engine.ladder.recent_checks import RecentChecks, recent_checks
from hearth.engine.ladder.recent_failures import RecentFailures
from hearth.engine.ladder.sibling_refusals import SiblingRefused, record_refusal, watching
from hearth.engine.ladder.signed_in import BulkAfterCheck, after_check, noted
from hearth.engine.office.notebook import notebook_view
from hearth.engine.result import ScrapeResult
from hearth.engine.table.read import needs_source
from hearth.engine.table.text import cached_workbook, downloaded_rows, has_rows
from hearth.models import Document, Mode, ScrapeOptions
from hearth.output.warning_text import marked_incomplete
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.ports import Admission, DocumentCache, Gatekeeper
from hearth.reading.early_answer import early_answer, read_key, reply_left
from hearth.reading.focus import current_focus, table_export
from hearth.reading.request_budget import RequestBudget, current_budget
from hearth.reading.steps import finish_read, note_pacing, read_steps, timed
from hearth.reading.timing import ReadTiming
from hearth.registry import before_snapshot, observe_session
from hearth.request_context import (
    current_job,
    glancing,
    original_redirect,
)
from hearth.shopping import mark_remote_shopping
from hearth.system import desktop
from hearth.text.links import clean_url

log = logging.getLogger(__name__)


class Engine:
    def __init__(  # noqa: PLR0913 - injectable resources owned by the engine
        self,
        settings: Settings | None = None,
        *,
        cache: DocumentCache | None = None,
        gate: Gatekeeper | None = None,
        fallback: FallbackProvider | None = None,
        passes: PassStore | None = HOME_PASSES,
        unlock_available: bool | None = None,
        browser: ChromeManager | None = None,
        direct: DirectClient | None = None,
        endpoints: EndpointCooldown | None = None,
    ) -> None:
        self.settings = settings or Settings()
        # Cookies a person's passed check left behind (`hearth unlock`); None disables them.
        self.passes = PassUse(passes)
        # A pass from the person's Chrome window does not fit a headless reader.
        passes_fit = (
            runs_hidden(self.settings.browser) if unlock_available is None else unlock_available
        )
        self.unlock_available = (
            passes_fit and desktop.present() if unlock_available is None else unlock_available
        )
        self.cache = cache if cache is not None else SQLiteCache(settings=self.settings.cache)
        self._owns_cache = cache is None
        self.open_pages = OpenPages(self.settings.cache)
        self.unfinished = UnfinishedFiles(self.settings.cache.open_page_s)
        self.gate = gate if gate is not None else PolicyGate(self.settings)
        self._checks = (
            recent_checks(self.gate) if isinstance(self.gate, PolicyGate) else RecentChecks()
        )
        # Timeouts and resets of an address, answered for two minutes (recent_failures.py).
        self._failures = RecentFailures()
        # Callers of one cold page that arrive together wait for the first one's cache write.
        self._cold = ColdReads()
        # Pages that finish behind an early reply; they give their tab to a read that needs it.
        full = self.gate.wanted if isinstance(self.gate, PolicyGate) else lambda host: False
        self.finishing = FinishingReads(self.settings.browser.max_tabs, full)
        if isinstance(self.gate, PolicyGate):
            self.gate.on_full_host = self.finishing.host_wanted
        slots = self.finishing.tabs
        self._attachments = PendingAttachments()
        self.browser = (
            browser
            if browser is not None
            else ChromeManager(self.settings.browser, slots=slots, proxied=True)
        )
        self.direct = direct if direct is not None else DirectClient(self.gate)
        # Each table worker may use 256 MiB. A batch can name a hundred files.
        self._table_slots = asyncio.Semaphore(2)
        self._api_data = api_data.APIData(self.gate, self.passes)
        # One per daemon: an API that said it is out of quota is skipped for every page.
        self.endpoints = endpoints if endpoints is not None else EndpointCooldown()
        self.changes_reader = ChangesReader()
        self._fallback = FallbackRouter(self.settings, self.gate, self.cache, fallback)
        self._recovery = BrowserRecovery(self.settings, self.gate, slots)
        self._browser_http = BrowserHTTP(self.settings, self.gate)
        self._public_html = PublicHTMLHTTP(self._browser_http, self.passes)
        self.browser_reader = BrowserReader(
            self.settings,
            self.gate,
            self.browser,
            self._attachments,
            self.passes,
            passes_fit=passes_fit,
            observe_session=observe_session,
            before_snapshot=before_snapshot,
            finishing=self.finishing,
        )
        # Plain HTTP for hosts whose pages read the same as in the browser ([http_first]).
        self.http_first = HTTPFirst(
            self.settings, self.gate, self._browser_http, self.passes, self.browser_reader.compare
        )

        self.public = PublicLadder(
            settings=self.settings,
            gate=self.gate,
            direct=self.direct,
            endpoints=self.endpoints,
            browser_reader=self.browser_reader,
            http_first=self.http_first,
            api=self._api_data,
            public_html=self._public_html,
            browser_http=self._browser_http,
            table_slots=self._table_slots,
            open_pages=self.open_pages,
            unfinished=self.unfinished,
        )

        copies = CopyReader(
            settings=self.settings,
            gate=self.gate,
            direct=self.direct,
            endpoints=self.endpoints,
            public=self.public,
        )
        self.page_recovery = PageRecovery(
            public=self.public,
            copies=copies,
            challenge=self._recovery,
            checks=self._checks,
            gate=self.gate,
            passes=self.passes,
            unlock_available=self.unlock_available,
        )

    async def __aenter__(self) -> Engine:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self.finishing.close()
        # Background comparisons may hold a browser page; stop them before the browser.
        await self.http_first.close()
        await self.open_pages.close()
        self.unfinished.close()
        try:
            await self._attachments.close()
        finally:
            await self.browser.close()
            await self.direct.close()
            await self._api_data.close()
            await self._public_html.close()
            await self._fallback.close()
            if self._owns_cache and isinstance(self.cache, SQLiteCache):
                await self.cache.close()

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[None]:
        """Retain the owned browser until the surrounding operation ends."""
        async with self.browser.operation():
            yield

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        return (await self.scrape_with_artifact(url, options)).document

    def ask_ahead(self, url: str, options: ScrapeOptions) -> Ahead | None:
        """Send a page's plain request before its read is decided (http_first/ahead.py).

        None: this address is not first asked for over plain HTTP, so there is nothing to gain.
        """
        normalized = clean_url(url)
        if (
            not normalized
            or not normalized.startswith(("http://", "https://"))
            or adapter_handles(normalized)
        ):
            return None
        ahead = Ahead(normalized)
        ahead.task = asyncio.create_task(self._ask_ahead(ahead, options))
        return ahead

    async def _ask_ahead(self, ahead: Ahead, options: ScrapeOptions) -> RawResource | str:
        # This task's own context. The page's read is bulk work (read_set.py), so its request sent
        # ahead keeps the host's learned pace and crawl delay too, and teaches them.
        current_budget.set(None)
        current_job.set("batch")
        try:
            admission = await self.gate.allows(ahead.url)
            route = await selected_route_name(self.gate, ahead.url)
            if not admission.allowed or not admission.retry_on_block or route != "direct":
                return NOT_ASKED
            with route_scope(route, route_partition(self.gate)):
                _, cached, _ = await self._lookup_cached(ahead.url, options)
                if cached is not None:
                    return NOT_ASKED
                return await self.http_first.ask_ahead(ahead, options)
        except Exception as exc:
            log.info("Asked ahead: not sent (%s)", type(exc).__name__)
            return NOT_ASKED

    async def changes(self, target: Target, since: date, changelogs: bool = True) -> ChangesReport:
        """Releases since a date from the registry and GitHub, with the adapters' cool-down."""
        context = FetchContext(
            target.label,
            self.direct,
            self.gate,
            no_browser,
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
        normalized = clean_url(url)
        if not normalized or not normalized.startswith(("http://", "https://")):
            return ScrapeResult(outcomes.error(url, "Invalid HTTP(S) URL"))
        trace: RouteTrace | None = None
        route = "direct"
        budget = RequestBudget.for_page(options)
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
                budget.in_hand = None
                result = await self._project(_as_notebook(result, options.mode), budget.deadline)
            self._remember(normalized, result.document, options, budget.timing, trace.partition)
            note_pacing(budget.timing.host.seconds)
            return result
        except HostCooldown as pause:
            trace = trace or RouteTrace(route, "")
            return ScrapeResult(outcomes.stamped(trace, pause.document(url), start))
        except Exception as exc:
            if isinstance(exc, TimeoutError) and trace and (held := _held(budget, trace, start)):
                self._remember(normalized, held.document, options, budget.timing, trace.partition)
                return _as_notebook(held, options.mode)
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
                error = outcomes.refused(url, refusal, elapsed_ms)
            else:
                # A PermissionError without an OS error number is hearth's own refusal.
                refused = isinstance(exc, PermissionError) and exc.errno is None
                error = outcomes.error(
                    url,
                    message,
                    elapsed_ms=elapsed_ms,
                    timing=budget.timing,
                    refused=refused,
                    single=budget.wall_deadline is not None,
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
        if (export := table_export.get()) is not None and has_rows(document):
            # A save of rows read inline (a CSV or TSV at an address with no data-file name)
            # writes the rows the query matches, like a save of a downloaded data file.
            rows = await downloaded_rows(
                document, focus, deadline, self._table_slots, export=export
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
        if not document.ok and timing.file and timing.file.kept:
            return  # The next call goes on with the download.
        # A page that ran out of time behind its early answer did show its text.
        if reply_left() and not document.ok:
            return
        self._failures.remember(
            url, document, options, partition, at_page_limit=timing.reached_page_limit
        )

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
                result = await self.public.original(url, options, budget.deadline)
            return replace(result, document=outcomes.stamped(trace, result.document, started))
        if (
            remembered := self._failures.answer(url, options, trace.partition, timing=budget.timing)
        ) is not None:
            # This address timed out or reset moments ago: do not pay again.
            return ScrapeResult(outcomes.stamped(trace, remembered, started))
        try:
            return await self._read_cached_or_live(url, options, budget, started, admission, trace)
        except SiblingRefused as stopped:
            answer = outcomes.hint(
                stopped.answer, url, admission.retry_on_block, self.unlock_available
            )
            return ScrapeResult(outcomes.stamped(trace, answer, started))

    async def _read_cached_or_live(
        self,
        url: str,
        options: ScrapeOptions,
        budget: RequestBudget,
        started: float,
        admission: Admission,
        trace: RouteTrace,
    ) -> ScrapeResult:
        if (slot := early_answer.get()) is not None:
            slot.key = read_key(url, options, trace.partition)
            slot.dress = lambda doc: mark_remote_shopping(outcomes.stamped(trace, doc, started))
        key = cold_key(url, options, trace.partition) if budget.wall_deadline is not None else None
        # The place is taken before the cache check, so a leader that stores its reading
        # between that check and the wait still wakes this caller.
        with self._cold.enter(key) as place:
            return await self._read_once(url, options, budget, started, admission, trace, place)

    async def _waited(
        self,
        url: str,
        options: ScrapeOptions,
        budget: RequestBudget,
        trace: RouteTrace,
        place: Place,
    ) -> Place | None:
        """Wait for a read of this page that runs already; the place to look again from, if any.

        Whatever that read stored answers this caller through the ordinary cache checks; when it
        left nothing, this caller reads the page. Neither wait hands over a document.
        """
        running = (
            self.finishing.running(read_key(url, options, trace.partition))
            if budget.wall_deadline is not None
            and not (options.fresh or options.screenshots or options.max_age_s is not None)
            else None
        )
        if running is not None:
            with budget.reader_queue():
                await asyncio.wait({running})
            return place
        # Only a competing miss could wait on another caller. Keep the pass store off
        # the hot cache path and out of uncontended reads.
        if place.behind and not await self._carries_pass(url):
            with budget.reader_queue():
                await place.leader_done()
            return APART
        return None

    async def _carries_pass(self, url: str) -> bool:
        """Whether the browser would send a stored pass (a person's cleared check) to this page."""
        store, host = self.passes.store, urlsplit(url).hostname
        return bool(store and host and await asyncio.to_thread(store.for_host, host))

    async def _read_once(
        self,
        url: str,
        options: ScrapeOptions,
        budget: RequestBudget,
        started: float,
        admission: Admission,
        trace: RouteTrace,
        place: Place,
    ) -> ScrapeResult:
        retry_on_block = admission.retry_on_block
        requested = options
        requested_fallback = options.fallback
        options = await self._fallback.options(url, options)
        cache_options, cached, store = await self._lookup_cached(url, options)
        incomplete_copy = cached is not None and cached.ok and marked_incomplete(cached)
        if (
            cached
            and retry_on_block
            and (passable(cached) or archived_check(cached))
            and await self.passes.newer_than(url, cached.fetched_at)
        ):
            cached = None  # the cached block predates a pass for this site; read with it
        cached, workbook = await cached_workbook(store, self.gate, url, cache_options, cached)
        native = await self._cached_native(url, cache_options, cached)
        # An open page holding a whole data file is the file: rows are read from its text.
        whole_file = store is self.open_pages and cached is not None and has_rows(cached)
        # A cache may coalesce fragments, but adapters can render distinct fragment views.
        if (
            cached
            and not stale_page_verdict(cached)
            and (native is not None or not stale_cached_read(cached, options))
            and (
                native is not None
                or SUMMARY_CHARS in cached.meta
                or whole_file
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
            outcomes.retain_batch_refusal(
                reused.document, url, retry_on_block, self.unlock_available
            )
            async with watching(url, options) if not reused.document.ok else nullcontext():
                recovered = (
                    reused
                    if cached.tier == "fallback"
                    or (cached.block and cached.block.kind == "verification_widget")
                    else await self.page_recovery.cached(
                        url, options, budget.deadline, reused, retry_on_block
                    )
                )
            if recovered.document is reused.document:
                # Neither answered: the remembered result stands, with the unlock step where
                # one applies.
                document = outcomes.hint(
                    reused.document, url, retry_on_block, self.unlock_available
                )
                return replace(reused, document=noted(document, recovered.note))
            result = recovered
        else:
            if (after := await self._waited(url, requested, budget, trace, place)) is not None:
                return await self._read_once(
                    url, requested, budget, started, admission, trace, after
                )
            result = await self.page_recovery.live(
                url, options, budget.deadline, retry_on_block, cache_options
            )
            if result.remembered_recovery:
                return replace(result, document=outcomes.stamped(trace, result.document, started))
        document = reddit.explain_block(result.document)
        if not result.stop_recovery and not refused_public_http(document):
            async with watching(url, options) if document.status == "blocked" else nullcontext():
                document = await timed(
                    "fallback",
                    self._fallback.recover(
                        document, options, budget.deadline, requested=requested_fallback
                    ),
                )
        document = mark_remote_shopping(outcomes.stamped(trace, document, started))
        if document.ok and budget.timing.retained_document is not None:
            # Recovery produced a reading. If the deadline interrupts its cache write,
            # the batch returns that reading in place of the earlier refusal.
            budget.timing.retained_document = outcomes.hint(
                document, url, retry_on_block, self.unlock_available
            )
        self._checks.clear_on_success(document)
        # A connected reader may have a setup or grant that the user can fix immediately.
        if (
            result.note is None
            and not document.cached
            and failed_recovery(document)
            and not deadline_limited_block(document)
        ):
            self._checks.remember(
                url,
                outcomes.hint(document, url, retry_on_block, self.unlock_available),
                recovery=cache_options,
            )
        # A glance can hold less than the page; the next scrape must read the page itself.
        # What a glance reads whole, by the route a scrape takes, is cached: a site API, a
        # file, a trusted host's plain reading (deep search and evidence calls alike).
        partial = glancing.get() and (holds_less(document) or budget.lost_optional)
        # A signed-in reading is never cached; the public result it answered for is, as it
        # would have been without it, so a repeat within the block's lifetime skips the check.
        remembered = (
            outcomes.stamped(trace, reddit.explain_block(result.replaced), started)
            if result.replaced is not None
            else document
        )
        document = noted(
            outcomes.hint(document, url, retry_on_block, self.unlock_available), result.note
        )
        # The original blocked snapshot/raw input cannot replay provider Markdown.
        answer = (
            ScrapeResult(document)
            if document.tier == "fallback"
            else replace(result, document=document)
        )
        budget.in_hand = answer
        if (
            not options.screenshots
            and not partial
            and not remembered.cached
            and not remembered.meta.get("focused_read")
            and remembered.meta.get("workbook") != "session"
            and "picture" not in remembered.meta
            and (not marked_incomplete(remembered) or (remembered.ok and result.replaced is None))
            and remembered.tier != "connected_browser"
        ):
            await timed("cache_write", self._store_read(url, options, remembered, result))
        return answer

    async def _lookup_cached(
        self, url: str, options: ScrapeOptions
    ) -> tuple[ScrapeOptions, Document | None, DocumentCache]:
        """The reusable reading, the options it is kept under and where it came from."""
        if options.fresh:
            self.open_pages.release(url)  # a reload: the page still open goes first
        # Screenshot files are written per read; a cached document would point at old images.
        reuse = not options.fresh and not options.screenshots
        asked = self._browser_http.options(self._recovery.options(options), url)
        store, cache_options, cached = self.cache, asked, None
        # The disk cache first; then the page still open, for what a response forbade storing.
        for store in (self.cache, self.open_pages) if reuse else ():
            cache_options, cached = asked, await timed("cache_read", store.get(url, asked))
            if cached is None and asked.browser_recovery:
                # A batch, evidence or deep-search read is taken with recovery off and cached
                # under that key. Its ok reading, or the site's own 404, is what this read would
                # get: recovery acts only on a block (cache/recovery.py).
                unrecovered = asked.model_copy(update={"browser_recovery": False})
                earlier = await timed("cache_read", store.get(url, unrecovered))
                if earlier is not None and recovery_independent(earlier):
                    cached, cache_options = earlier, unrecovered
            if cached is not None:
                break
        if cached is not None and failed_recovery(cached) and self._checks.recorded_recovery(url):
            # The origin record below owns this failure. A later success on another URL
            # clears it too; an old blocked row in SQLite must not resurrect it.
            cached = None
        # A redirect may now be denied. Serving stored bytes needs no DNS answer.
        if cached and cached.final_url != url:
            destination = await self.gate.allows(cached.final_url)
            if not destination.allowed and not destination.dns_unavailable:
                cached = None
        return cache_options, cached, store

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
            await self.cache.put(
                url,
                stored_options,
                doc,
                source=view_input(result, doc),
                storable=may_store(result, doc),
            )
        elif may_store(result, doc):
            await self.cache.put(url, stored_options, doc)
        # A pass's cookies can be the person's own session: such a page is not held.
        held = may_hold_open(result, doc) and not (
            await self._carries_pass(url) or await self._carries_pass(doc.final_url)
        )
        source = open_input(result, doc) if held else None
        await self.open_pages.put(url, stored_options, doc, source=source, storable=held)


def _held(budget: RequestBudget, trace: RouteTrace, started: float) -> ScrapeResult | None:
    """The finished reading of a read whose deadline interrupted what follows it."""
    held: ScrapeResult | None = budget.in_hand
    if held is None or not budget.expired or _selects(held):
        return None
    note_pacing(budget.timing.host.seconds)
    document = outcomes.stamped(trace, held.document, started)
    return replace(held, document=mark_remote_shopping(document))


def _as_notebook(result: ScrapeResult, mode: Mode) -> ScrapeResult:
    """A notebook as its cells; the kept bytes and the cache stay the file's JSON."""
    focus = current_focus.get()
    view = notebook_view(result.document, mode, focus.query if focus else None)
    return result if view is result.document else replace(result, document=view)


def _selects(result: ScrapeResult) -> bool:
    """Whether `_project` would still pick this call's rows or fields from the reading."""
    document, focus = result.document, current_focus.get()
    if document.meta.get("workbook") and (focus or table_export.get()):
        return True
    if table_export.get() is not None and has_rows(document):
        return True
    return focus is not None and (bool(document.meta.get("native_record")) or has_rows(document))
