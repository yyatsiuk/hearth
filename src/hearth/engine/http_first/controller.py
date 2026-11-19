"""HTTP first for hosts that have earned it; the browser otherwise (docs/DESIGN.md 5).

An untrusted host's page is read in the browser exactly as without this path. After the
reply, a background comparison asks the same URL over plain HTTP, extracts it without a
browser and compares the two readings; agreement adds to the host's record, disagreement
resets it. A host with `agreements` agreeing comparisons in a row is trusted: its pages
are asked over plain HTTP first, and a response that passes the checks is returned without
rendering. Anything else goes to the browser as if HTTP had never been tried. Every
`spot_check_every`-th HTTP read of a trusted host is also read in the browser in the
background; one reading that differs makes the host untrusted again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from hearth.config import HTTPFirstSettings, Settings
from hearth.connected_browser.origins import normalize_origin
from hearth.egress.context import current_trace, route_scope
from hearth.engine.browser_http.controller import BrowserHTTP
from hearth.engine.direct import DirectClient, RawResource, looks_direct
from hearth.engine.http_first.agreement import Agreement, agreement
from hearth.engine.http_first.checks import MIN_WORDS, document_verdict, plain_verdict
from hearth.engine.http_first.client import plain_client
from hearth.engine.http_first.extract import read_plain
from hearth.engine.http_first.record import HostRecords, host_of
from hearth.engine.pass_use import PassUse
from hearth.engine.public_html_http import render_required
from hearth.models import Document, ScrapeOptions
from hearth.policy import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_budget import RequestBudget, current_budget, request_deadline
from hearth.request_context import copies_allowed, current_job, glancing

log = logging.getLogger(__name__)
# Agreement is the smaller of recall and precision of four-word runs (agreement.py).
# EARN is what a comparison needs to count toward trust. A host that only just agrees is a
# poor guide to its next pages: over 1,790 stored browser reads on 400 hosts (2026-11-18),
# where a host's first two pages both scored 0.95 or more, 92.7% of its later pages scored
# 0.9 or more; where they scored 0.9 to 0.95, 75.3% did (docs/DESIGN.md section 5).
EARN = 0.95
# KEEP is what a spot check of a trusted host needs to keep the trust: a served page this
# close to the browser reading is the small difference the eval calibration accepts (at
# 0.9, 50 of 69 pages agree, one missing an eval needle; at 0.8 a page whose code blocks
# scripts draw also agrees).
KEEP = 0.9
# At most this many background comparisons and spot checks run at once, one per host.
MAX_BACKGROUND = 2
# A spot check is an ordinary browser read; a comparison is one plain request.
SPOT_CHECK_S = 30.0
type BrowserRead = Callable[[str, ScrapeOptions], Awaitable[Document]]


class Read(Protocol):
    """The ladder's result; only its document is read here."""

    @property
    def document(self) -> Document: ...


@dataclass(frozen=True, slots=True)
class PlainRead:
    raw: RawResource | None
    document: Document | None
    reason: str  # why the read goes to the browser; empty when it may be served


def comparable(document: Document, url: str) -> bool:
    """A browser reading worth comparing with: the live page itself, read in full."""
    warnings = set(document.diagnostics.warnings)
    return (
        document.ok
        and document.tier == "browser"
        and document.content_type == "html"
        and document.stats.words >= MIN_WORDS
        and not warnings & {"thin_content", "archived_copy", "open_copy"}
        and host_of(document.final_url) == host_of(url)
    )


class HTTPFirst:
    def __init__(
        self,
        settings: Settings,
        gate: Gatekeeper,
        control: BrowserHTTP,
        passes: PassUse,
        browser: BrowserRead,
        store: HostRecords | None = None,
    ) -> None:
        self._settings, self.gate = settings, gate
        self.control, self.passes, self._browser = control, passes, browser
        self.store = store if store is not None else HostRecords()
        self._client: DirectClient | None = None
        self._tasks: dict[str, asyncio.Task[None]] = {}

    @property
    def config(self) -> HTTPFirstSettings:
        settings = self.gate.settings if isinstance(self.gate, PolicyGate) else self._settings
        return settings.http_first

    async def close(self) -> None:
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def drain(self) -> None:
        """Wait for background comparisons and spot checks (evals and tests)."""
        while tasks := tuple(self._tasks.values()):
            await asyncio.gather(*tasks, return_exceptions=True)

    async def eligible(self, url: str, options: ScrapeOptions) -> bool:
        """An ordinary HTML read that a plain response could answer."""
        if (
            not self.config.enabled
            # browser_http=false asks for the browser; true asks for the public-HTML path.
            or options.browser_http is not None
            or self.control.enabled(options, public_html=True)
            or looks_direct(url)
            or render_required(url, options)
            or glancing.get()
            or not copies_allowed.get()
            or current_job.get() in {"crawl", "eval"}
        ):
            return False
        origins = self.control.settings.connected_browser.login_fallback_origins
        try:
            if origins and normalize_origin(url) in origins:
                return False
        except ValueError:
            return False
        # A pass belongs to the browser that carries its cookies.
        return not await self.passes.newer_than(url, datetime.fromtimestamp(0, UTC))

    async def can_reuse(self, document: Document, options: ScrapeOptions) -> bool:
        if document.meta.get("html_source") != "http_first":
            return True
        return (
            self.config.enabled
            and options.browser_http is None
            and (await self.store.get(document.url)).trusted
        )

    async def read[R: Read](
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        browser: Callable[[], Awaitable[R]],
        served: Callable[[Document, RawResource | None], R],
    ) -> R:
        """The page: over plain HTTP for a trusted host when it passes, else `browser()`."""
        if not await self.eligible(url, options):
            return await browser()
        if (await self.store.get(url)).trusted:
            plain = await self._plain(url, options, deadline)
            if plain.document is not None:
                await self._served(url, options, plain.document)
                return served(plain.document, plain.raw)
            result = await browser()
            # The browser read what HTTP could not: this host's pages are not reliably plain.
            # Running out of the request's own time says nothing about the host.
            if plain.reason != "no_time" and comparable(result.document, url):
                await self.store.compared(url, False, self.config.agreements)
                log.info("HTTP-first: %s untrusted (%s)", host_of(url), plain.reason)
            return result
        result = await browser()
        if comparable(result.document, url):
            self._spawn(url, self._compare(url, options, result.document))
        return result

    async def _served(self, url: str, options: ScrapeOptions, document: Document) -> None:
        every = self.config.spot_check_every
        if not self._room(url):
            # Counted, but a due check waits for a read that finds room for it.
            await self.store.served(url, every, can_check=False)
            return
        # The background slot is taken before the record is read, so a due check can start.
        self._spawn(url, self._count_and_check(url, options, document, every))

    async def _count_and_check(
        self, url: str, options: ScrapeOptions, document: Document, every: int
    ) -> None:
        if await self.store.served(url, every, can_check=True):
            await self._spot_check(url, options, document)

    def _room(self, url: str) -> bool:
        running = {host for host, task in self._tasks.items() if not task.done()}
        return host_of(url) not in running and len(running) < MAX_BACKGROUND

    def _spawn(self, url: str, work: Coroutine[Any, Any, None]) -> None:
        host = host_of(url)
        if not self._room(url):
            work.close()  # bounded: a host already being compared, or the limit is reached
            return
        task = asyncio.create_task(self._background(work))
        self._tasks[host] = task
        task.add_done_callback(lambda done: self._finished(host, done))

    def _finished(self, host: str, task: asyncio.Task[None]) -> None:
        if self._tasks.get(host) is task:
            del self._tasks[host]

    @staticmethod
    async def _background(work: Coroutine[Any, Any, None]) -> None:
        # The task runs in a copy of the request's context. The reply's budget and route
        # trace belong to the finished request; this work gets its own.
        current_budget.set(None)
        trace = current_trace.get()
        try:
            with route_scope(
                trace.primary if trace else "direct", trace.partition if trace else ""
            ):
                await work
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Background work never affects a reply; it only fails to add evidence.
            log.warning("HTTP-first background check failed (%s)", type(exc).__name__)

    async def _admitted(self, url: str) -> bool:
        # Policy may have changed since the reply; a rule against second attempts holds.
        admission = await self.gate.allows(url)
        return admission.allowed and admission.retry_on_block

    async def _compare(self, url: str, options: ScrapeOptions, browser: Document) -> None:
        if not await self._admitted(url):
            return
        # Waiting for the host's pacing slot is not the host's answer time.
        async with RequestBudget(self.config.timeout_s * 2, exclude_queue=True) as budget:
            plain = await self._plain(url, options, budget.deadline)
        found = (
            agreement(browser.markdown, plain.document.markdown)
            if plain.document is not None
            else Agreement(0.0, 0.0)
        )
        agreed = found.score >= EARN
        record = await self.store.compared(url, agreed, self.config.agreements)
        log.info(
            "HTTP-first comparison: %s recall=%.3f precision=%.3f %s streak=%d trusted=%s",
            host_of(url),
            found.recall,
            found.precision,
            plain.reason or ("agrees" if agreed else "differs"),
            record.streak,
            record.trusted,
        )

    async def _spot_check(self, url: str, options: ScrapeOptions, served: Document) -> None:
        if not await self._admitted(url):
            return
        browser = await self._browser(url, options.model_copy(update={"timeout_s": SPOT_CHECK_S}))
        if not comparable(browser, url):
            return  # the browser could not read it either: no evidence about the host
        found = agreement(browser.markdown, served.markdown)
        record = await self.store.compared(url, found.score >= KEEP, self.config.agreements)
        log.info(
            "HTTP-first spot check: %s recall=%.3f precision=%.3f trusted=%s",
            host_of(url),
            found.recall,
            found.precision,
            record.trusted,
        )

    async def _plain(self, url: str, options: ScrapeOptions, deadline: float) -> PlainRead:
        started = time.monotonic()
        fetched = await self._fetch(url, deadline)
        if isinstance(fetched, str):
            return PlainRead(None, None, fetched)
        if reason := plain_verdict(fetched) or (
            "other_host" if host_of(fetched.final_url) != host_of(url) else None
        ):
            return PlainRead(fetched, None, reason)
        extracting = time.monotonic()
        try:
            document = await asyncio.to_thread(read_plain, fetched, options)
        except (ValueError, RecursionError) as exc:
            return PlainRead(fetched, None, f"extract_{type(exc).__name__}")
        if reason := document_verdict(document):
            return PlainRead(fetched, None, reason)
        timed = document.diagnostics.model_copy(
            update={
                "navigation_ms": int((extracting - started) * 1000),
                "extraction_ms": int((time.monotonic() - extracting) * 1000),
            }
        )
        return PlainRead(fetched, document.model_copy(update={"diagnostics": timed}), "")

    async def _fetch(self, url: str, deadline: float) -> RawResource | str:
        """The response, or why there is none."""
        seconds = min(self.config.timeout_s, (request_deadline(deadline) - time.monotonic()) / 2)
        if seconds < 1:
            return "no_time"
        if self._client is None:
            self._client = plain_client(self.gate)
        budget = current_budget.get()
        try:
            async with RequestBudget(seconds, exclude_queue=bool(budget and budget.exclude_queue)):
                return await self._client.fetch(url, timeout=seconds)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Refusals, timeouts, oversized bodies and denied redirects: the browser reads it.
            return f"fetch_{type(exc).__name__}"
