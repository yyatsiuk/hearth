"""HTTP first for hosts that have earned it; the browser otherwise (docs/DESIGN.md 5).

An untrusted host's page is read in the browser exactly as without this path. After the
reply, a background comparison asks the same URL over plain HTTP, extracts it without a
browser and compares the two readings; agreement adds to the host's record, disagreement
resets it. A host with `agreements` agreeing comparisons in a row is trusted: its pages
are asked over plain HTTP first, and a response that passes the checks is returned without
rendering. Anything else goes to the browser as if HTTP had never been tried. Every
`spot_check_every`-th HTTP read of a trusted host is also read in the browser in the
background; one reading that differs makes the host untrusted again.

A browser read of an untrusted host's page still running `[http_rescue] after_s` after it
began asks the page over plain HTTP beside it (rescue.py). That one request is the read's
comparison; when Chrome runs out of time and the plain reading passed, it is the reply.

The browser read of a page whose own markup names a system that sends its whole text at once ends
with the response Chrome received (first_response.py); the comparison follows it as any other.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol

import httpx

from hearth.config import HTTPFirstSettings, Settings
from hearth.egress.browser_errors import browser_error_label
from hearth.egress.context import current_trace, route_scope
from hearth.engine.browser.pass_use import PassUse
from hearth.engine.direct.client import BodyTooLarge, DirectClient, RawResource, looks_direct
from hearth.engine.direct.public_html_http import render_required
from hearth.engine.document.outside_text import with_outside_text
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.http_first.agreement import Agreement, agreement
from hearth.engine.http_first.ahead import NOT_ASKED, Ahead, asked_ahead
from hearth.engine.http_first.checks import (
    COPY_SOURCE,
    EMPTY_SHELL,
    MIN_WORDS,
    NO_RESPONSE,
    RESCUE_FAILED,
    TOO_LARGE,
    CopyUnreachable,
    document_verdict,
    empty_plain_read,
    plain_verdict,
    scripted_empty,
    shell_plain_read,
    shows_empty_result,
    unanswered,
    unfilled_plain_read,
)
from hearth.engine.http_first.client import plain_client
from hearth.engine.http_first.extract import read_plain
from hearth.engine.http_first.first_response import SOURCE as FIRST_RESPONSE
from hearth.engine.http_first.first_response import first_reading
from hearth.engine.http_first.record import HostRecords, host_of, same_site_host
from hearth.engine.http_first.refusals import PlainRefusals, refusal
from hearth.engine.http_first.rescue import (
    MARGIN_S,
    SOURCE,
    abandoned,
    cancel_and_join,
    read_for,
    rescued,
    start_after,
    timed_out,
    wait_for_browser,
)
from hearth.engine.http_first.sheets import LinkedSheets
from hearth.engine.http_first.shell import REASON as SHELL
from hearth.engine.http_first.stand_in import held_back, race, stood_in
from hearth.engine.http_first.turns import plain_turns
from hearth.engine.http_first.whole_systems import keeps_text_elsewhere
from hearth.engine.impersonate.controller import BrowserHTTP
from hearth.engine.ladder.signed_in import after_check
from hearth.engine.ladder.still_loading import still_loading
from hearth.models import Document, ScrapeOptions
from hearth.origin import normalize_origin
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import RequestBudget, current_budget, request_deadline
from hearth.reading.steps import stop_task_steps, timed
from hearth.reading.timing import ReadTiming, timing_scope
from hearth.request_context import (
    StandIn,
    checking_page_date,
    copies_allowed,
    current_job,
    glancing,
    optional,
    plain_sent,
    standing_in,
    urgent,
)
from hearth.temporal import has_page_dateline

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
# An archive needs longer than a site: it sent the HTML of two copies in 6.2 and 8.4 s (2026-12-25).
COPY_S = 15.0
# Of the time left: Chrome, when it has to follow, finds the copy already fetched by the archive.
COPY_SHARE = 0.6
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


_HOSTS_NOTED = 2000


async def _pass_on(sent: asyncio.Event, waiting: asyncio.Event | None) -> None:
    await sent.wait()
    if waiting is not None:
        waiting.set()


def _declined() -> None:
    """An evidence call's page read without a plain reading to stand in (read_set.py)."""
    if (slot := standing_in.get()) is not None:
        slot.declined()


_NOT_A_REFERENCE = frozenset(
    {"thin_content", "hidden_text", "archived_copy", "open_copy", "script_error_screen"}
)


def _empty_in_both(plain: PlainRead, browser: Document) -> bool:
    """A scripted empty plain response beside a render that shows the empty result too."""
    return plain.reason == EMPTY_SHELL and shows_empty_result(browser.markdown)


def comparable(document: Document, url: str) -> bool:
    """A reading worth comparing with: the live page itself, read in full from Chrome."""
    warnings = set(document.diagnostics.warnings)
    return (
        document.ok
        and (document.tier == "browser" or document.meta.get("html_source") == FIRST_RESPONSE)
        and document.content_type == "html"
        and not document.meta.get("pending_page_data")
        and document.stats.words >= MIN_WORDS
        # A served reading in place of a rendered error screen is not a browser reading.
        # Nor is text the browser did not show (hidden_text.py).
        and not warnings & _NOT_A_REFERENCE
        and not any(w.startswith(INCOMPLETE) for w in warnings)
        and same_site_host(document.final_url, url)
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
        self.refusals = PlainRefusals()
        # By host, latest last: whether its last plain reading passed the checks.
        self._last_passed: dict[str, bool] = {}
        self._date_refusals = PlainRefusals()
        self._client: DirectClient | None = None
        # The page's linked style sheets, fetched once per daemon through `_client` (sheets.py).
        self._sheets = LinkedSheets()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Cancelled work still ending: browser reads given up for a rescue (closing their
        # page) and rescues no longer needed. close() joins them before Chrome is closed.
        self._abandoned: set[asyncio.Future[Any]] = set()

    @property
    def config(self) -> HTTPFirstSettings:
        return self._current.http_first

    @property
    def _current(self) -> Settings:
        return self.gate.settings if isinstance(self.gate, PolicyGate) else self._settings

    @property
    def rescue_after_s(self) -> float:
        """Seconds before a running browser read also asks over plain HTTP; 0 is off."""
        return self._current.http_rescue.after_s

    async def close(self) -> None:
        await cancel_and_join((*self._tasks.values(), *self._abandoned))
        self._tasks.clear()
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def drain(self) -> None:
        """Wait for background comparisons, spot checks and abandoned work (evals, tests)."""
        while tasks := (*self._tasks.values(), *self._abandoned):
            await asyncio.gather(*tasks, return_exceptions=True)
            # Gathering work that has already finished returns without a turn of the event
            # loop, and the callbacks that take finished work out of these tables run only
            # on one. Without this turn the loop above never ended (one test run in 25).
            await asyncio.sleep(0)

    async def eligible(self, url: str, options: ScrapeOptions) -> bool:
        """An ordinary HTML read that a plain response could answer."""
        if (
            not self.config.enabled
            # browser_http=false asks for the browser; true asks for the public-HTML path.
            or options.browser_http is not None
            or self.control.enabled(options, public_html=True)
            or looks_direct(url)
            or render_required(url, options)
            # A read that must be the live page as shown, or only glances at it, renders it,
            # unless its call takes a plain reading (`standing_in`: an evidence call's page, a
            # page a deep search orders by). A window-only check needs the page's dateline.
            or (
                not checking_page_date.get()
                and standing_in.get() is None
                and (glancing.get() or not copies_allowed.get())
            )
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
        source = document.meta.get("html_source")
        if options.wait_for is not None and source in ("http_first", SOURCE, FIRST_RESPONSE):
            return False
        # Entries written before the value and template checks can still be inside their
        # cache lifetime.
        if (
            unfilled_plain_read(document)
            or shell_plain_read(document)
            or empty_plain_read(document)
        ):
            return False
        if source == SOURCE:
            # A rescue says nothing about the host; it stands while rescues are on.
            return self.config.enabled and self.rescue_after_s > 0 and options.browser_http is None
        if source == FIRST_RESPONSE:
            return self.config.enabled and options.browser_http is None
        if source != "http_first":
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
        # A host that refused a plain request lately wants a browser (refusals.py).
        if (
            self.refusals.recent(url)
            or not await self.eligible(url, options)
            or (plain_turns.get() is not None and not await self._reads_plain(url))
        ):
            _declined()
            return await browser()
        if checking_page_date.get():
            document = await self._dated_page(url, options, deadline)
            return served(stood_in(document), None) if document is not None else await browser()
        if (await self.store.get(url)).trusted:
            return await self._trusted_read(url, options, deadline, browser, served)
        if (slot := standing_in.get()) is not None:
            return await self._standing_in(url, options, deadline, browser, served, slot)

        async def first() -> R:
            extract = partial(self._first_response, url, options, deadline)
            return await first_reading(browser, extract, served, self._abandon)

        if self.rescue_after_s > 0:
            return await self._rescuing(url, options, deadline, first, served)
        result = await asyncio.create_task(first())
        self._follow(url, options, result.document, None)
        return result

    async def _reads_plain(self, url: str) -> bool:
        """Whether a plain request is likely to read the page, by its host's last plain reading.

        A plain request that fails takes one of the host's starts, 1.0 to 1.5 s apart, from the
        renders of the host's other pages in the same call.
        """
        last = self._last_passed.get(host_of(url))
        return (await self.store.get(url)).trusted if last is None else last

    def _note(self, url: str, plain: PlainRead) -> None:
        if plain.reason == "no_time":
            return  # never asked
        host = host_of(url)
        self._last_passed.pop(host, None)
        self._last_passed[host] = plain.document is not None
        if len(self._last_passed) > _HOSTS_NOTED:
            del self._last_passed[next(iter(self._last_passed))]

    async def whole_page(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        whole: Callable[[bytes], bool],
    ) -> PlainRead | None:
        """A plain reading of a page `whole` finds complete, trusted host or not.

        For a page whose API's limit is used up. The host's record is left alone.
        """
        if self.refusals.recent(url) or not await self.eligible(url, options):
            return None
        plain = await timed("plain", self._asked(url, options, deadline, only=whole))
        return plain if plain.document is not None else None

    async def stored_copy(
        self, url: str, options: ScrapeOptions, deadline: float
    ) -> Document | None:
        """A plain reading of an archive's stored copy, or None when Chrome has to read it.

        Raises CopyUnreachable when no answer came, or an error of the archive.

        The archive serves what it stored, so its record as a host says nothing about the next
        page, and no page adds to it or takes from it. The other checks are the same.
        """
        if not await self.eligible(url, options):
            return None
        plain = await timed("plain", self._asked(url, options, deadline, COPY_SHARE, copy=True))
        if plain.document is None:
            if (plain.reason or "").startswith((NO_RESPONSE, "http_")):
                raise CopyUnreachable(plain.reason)
            log.info("HTTP-first: an archived copy goes to the browser (%s)", plain.reason)
            return None
        meta = {**plain.document.meta, "html_source": COPY_SOURCE}
        return plain.document.model_copy(update={"meta": meta})

    async def _trusted_read[R: Read](
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        browser: Callable[[], Awaitable[R]],
        served: Callable[[Document, RawResource | None], R],
    ) -> R:
        plain = await timed("plain", self._plain(url, options, deadline))
        if plain.document is not None:
            body = plain.raw.body if plain.raw is not None else b""
            if await asyncio.to_thread(keeps_text_elsewhere, body):
                _declined()
                return await browser()  # about this page, not about how the host's pages read
            await self._served(url, options, plain.document)
            return served(plain.document, plain.raw)
        _declined()
        result = await browser()
        # The browser read what HTTP could not: this host's pages are not reliably plain.
        # Running out of the request's own time says nothing about the host, and neither does
        # an empty result the render shows too: that page is empty, not served wrongly.
        if (
            plain.reason != "no_time"
            and comparable(result.document, url)
            and not _empty_in_both(plain, result.document)
        ):
            await self._missed(url, plain.reason)
        return result

    async def _missed(self, url: str, reason: str) -> None:
        """A trusted host's page had to be read in the browser after all."""
        if reason == TOO_LARGE:
            return  # about this page's size, not about how the host's pages read
        if unanswered(reason):
            await self.store.unanswered(url, self.config.agreements)
        else:
            await self.store.compared(url, False, self.config.agreements)
        log.info("HTTP-first: %s untrusted (%s)", host_of(url), reason)

    async def _dated_page(
        self, url: str, options: ScrapeOptions, deadline: float
    ) -> Document | None:
        # Reserve three quarters of the remaining allowance for a render if the HTML
        # lacks a date. Bound extraction as well as the paced request.
        if self._date_refusals.recent(url):
            return None
        seconds = (request_deadline(deadline) - time.monotonic()) / 4
        try:
            async with asyncio.timeout(seconds):
                plain = await timed("plain", self._plain(url, options, deadline, share=1.0))
                if plain.document is not None and await asyncio.to_thread(
                    has_page_dateline, plain.document
                ):
                    return plain.document
        except TimeoutError:
            pass  # The browser has the remainder of the original deadline.
        return None

    async def _rescuing[R: Read](
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        browser: Callable[[], Awaitable[R]],
        served: Callable[[Document, RawResource | None], R],
    ) -> R:
        """The browser's reading; the plain one when Chrome runs out of time and it passed."""
        reading = asyncio.ensure_future(browser())
        rescue: asyncio.Task[PlainRead] | None = None
        try:
            left = request_deadline(deadline) - time.monotonic()
            await read_for(reading, start_after(self.rescue_after_s, left))
            if not reading.done():
                rescue = asyncio.create_task(self._rescue(url, options, deadline))
                await wait_for_browser(reading, rescue, lambda: request_deadline(deadline))
            if not reading.done():
                # Given up shortly before the deadline with a passing reading in hand. Its
                # cleanup goes on without delaying the reply; close() joins it.
                assert rescue is not None
                self._abandon(reading)
                return self._rescued(url, rescue.result(), served)
            try:
                result = reading.result()
            except Exception as exc:
                # Only running out of time is rescued; a block, refusal or 404 stands.
                if rescue is None or not timed_out(exc):
                    raise
                plain = await rescue
                if plain.document is None:
                    raise
                return self._rescued(url, plain, served)
            # Chrome ran out of time with text on screen. A plain reading that passed answers
            # as it did before such a page was read as it stood (still_loading.py).
            if (
                rescue is not None
                and still_loading(result.document)
                and (plain := await rescue).document is not None
            ):
                return self._rescued(url, plain, served)
        except BaseException as exc:
            budget = current_budget.get()
            if isinstance(exc, asyncio.CancelledError) and budget is not None and budget.expired:
                budget.in_hand = self._passing(url, rescue, served)
            if (
                isinstance(exc, asyncio.CancelledError)
                and budget is not None
                and budget.expired
                and not reading.done()
                and len(self._abandoned) < self._settings.browser.max_tabs
            ):
                # The deadline has already fired. Keep ownership of the tab through its
                # shielded close, as for a passing rescue. Shutdown joins it. At capacity
                # or on caller cancellation, finish cleanup here.
                self._abandon(reading)
                await cancel_and_join((rescue,))
            else:
                await cancel_and_join((reading, rescue))
            raise
        self._follow(url, options, result.document, rescue)
        return result

    async def _standing_in[R: Read](
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        browser: Callable[[], Awaitable[R]],
        served: Callable[[Document, RawResource | None], R],
        slot: StandIn,
    ) -> R:
        """An evidence call's page: the glance render, or its plain reading standing in.

        Chrome is held back while the plain request may still answer (`stand_in.held_back`,
        `[evidence] render_after_s`; 0 starts both at once). A page the person's own browser
        may take is not held: its render is what shows a wall there.

        The host's record is left alone: a glance and the plain reading can both miss what
        loads on scrolling and agree for that reason, and the call leaves nothing running
        after it returns, so no comparison follows it. A plain reading that is a page
        template is the exception: it resets the record by itself (`_distrust`).
        """
        after_s = 0 if after_check.get() else self._current.evidence.render_after_s
        reading = None if after_s else asyncio.ensure_future(browser())
        sent = asyncio.Event()
        plain = asyncio.create_task(self._rescue(url, options, deadline, sent))
        try:
            if reading is None:
                if (
                    early := await held_back(plain, sent, self._still_held(url, after_s))
                ) is not None:
                    assert early.document is not None
                    slot.offer(early.document.final_url)
                    return served(stood_in(early.document), early.raw)
                reading = asyncio.ensure_future(browser())
            offered = await race(reading, plain, slot)
            if offered is not None:
                assert offered.document is not None
                # The render is given up; its page closes without delaying the reply.
                self._abandon(reading)
                slot.track(reading)
                return served(stood_in(offered.document), offered.raw)
            try:
                result = reading.result()
            except Exception as exc:
                if not timed_out(exc):
                    raise
                late = await plain
                if late.document is None:
                    raise
                return served(stood_in(late.document), late.raw)
        except BaseException:
            await cancel_and_join((reading, plain))
            raise
        await cancel_and_join((plain,))
        return result

    @staticmethod
    def _still_held(url: str, after_s: float) -> float:
        """What is left of the wait before Chrome when the plain request left earlier."""
        call = asked_ahead.get()
        ahead = call.waiting(url) if call is not None else None
        if ahead is None or ahead.sent.at is None or (ahead.task and ahead.task.done()):
            return after_s  # with the answer here only reading it is left: Chrome waits for that
        return max(0.0, after_s - (asyncio.get_running_loop().time() - ahead.sent.at))

    def _passing[R](
        self,
        url: str,
        rescue: asyncio.Task[PlainRead] | None,
        served: Callable[[Document, RawResource | None], R],
    ) -> R | None:
        """The plain reading, if it had passed when the read's deadline came."""
        if rescue is None or not rescue.done() or rescue.cancelled():
            return None
        plain = rescue.result()
        return self._rescued(url, plain, served) if plain.document is not None else None

    @staticmethod
    def _rescued[R](
        url: str, plain: PlainRead, served: Callable[[Document, RawResource | None], R]
    ) -> R:
        assert plain.document is not None
        log.info("HTTP-first rescue: %s read over plain HTTP after a browser timeout", host_of(url))
        # The host's record is left alone: a timeout says nothing about how its pages read.
        return served(rescued(plain.document), plain.raw)

    def _follow(
        self,
        url: str,
        options: ScrapeOptions,
        document: Document,
        rescue: asyncio.Task[PlainRead] | None,
    ) -> None:
        """After the browser's reply, one plain request in all is the read's comparison."""
        work = (
            self._compare(url, options, document)
            if rescue is None
            else self._compare_rescue(url, options, document, rescue)
        )
        if comparable(document, url) and self._spawn(url, work):
            return
        work.close()
        if rescue is not None and not rescue.done():
            self._abandon(rescue)  # no comparison to make, or no room for one: dropped

    def _abandon(self, work: asyncio.Future[Any]) -> None:
        stop_task_steps(work)
        work.cancel()
        self._abandoned.add(work)
        work.add_done_callback(self._abandoned.discard)
        work.add_done_callback(abandoned)

    async def _compare_rescue(
        self, url: str, options: ScrapeOptions, browser: Document, rescue: asyncio.Task[PlainRead]
    ) -> None:
        plain = await rescue
        if plain.reason == "no_time":
            # The rescue never asked: the comparison asks now, as it does without a rescue.
            await self._compare(url, options, browser)
            return
        await self._record(url, browser, plain)

    async def _rescue(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        sent: asyncio.Event | None = None,
    ) -> PlainRead:
        """The page over plain HTTP, answered before the request's deadline less the margin.

        `sent` is set once the host's queue lets the request go.
        """
        plain_sent.set(sent)  # this task's own context
        ends = request_deadline(deadline) - MARGIN_S
        # Its own task: its queue waits must not pause the request's budget, which the
        # browser read beside it is using, and it may outlive a reply as the comparison.
        if (budget := current_budget.get()) and budget.wall_deadline is not None:
            # A parallel HTTP request rules out “never requested”, but its wait and site
            # times do not belong to the primary browser read.
            budget.timing.plain_rescue = ReadTiming()
            timing_scope.set(budget.timing.plain_rescue)
        current_budget.set(None)
        # An evidence call's renders hold the host's slots for seconds; its plain requests,
        # which free theirs within a second, start first (policy.py).
        urgent.set(standing_in.get() is not None)
        optional.set(standing_in.get() is None)
        try:
            # All the time left: the browser is already running and needs none of it back.
            return await self._plain(url, options, ends, share=1.0)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # The rescue never affects a reply beyond failing to provide one.
            log.warning("HTTP-first rescue failed (%s)", type(exc).__name__)
            return PlainRead(None, None, f"{RESCUE_FAILED}{type(exc).__name__}")

    async def _served(self, url: str, options: ScrapeOptions, document: Document) -> None:
        every = self.config.spot_check_every
        if standing_in.get() is not None or not self._room(url):
            # Counted, but a due check waits for a read that finds room for it; an
            # evidence call leaves nothing running after it returns.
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

    def _spawn(self, url: str, work: Coroutine[Any, Any, None]) -> bool:
        """Start background work; False when it was dropped for lack of room."""
        host = host_of(url)
        if not self._room(url):
            work.close()  # bounded: a host already being compared, or the limit is reached
            return False
        task = asyncio.create_task(self._background(work))
        self._tasks[host] = task
        task.add_done_callback(lambda done: self._finished(host, done))
        return True

    def _finished(self, host: str, task: asyncio.Task[None]) -> None:
        if self._tasks.get(host) is task:
            del self._tasks[host]

    @staticmethod
    async def _background(work: Coroutine[Any, Any, None]) -> None:
        # The task runs in a copy of the request's context. The reply's budget and route
        # trace belong to the finished request; this work gets its own.
        current_budget.set(None)
        timing_scope.set(None)
        optional.set(True)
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
            label = browser_error_label(exc)
            log.warning("HTTP-first background check failed (%s)", label)

    async def _admitted(self, url: str) -> bool:
        # Policy may have changed since the reply; a rule against second attempts holds.
        admission = await self.gate.allows(url)
        return admission.allowed and admission.retry_on_block

    async def _compare(self, url: str, options: ScrapeOptions, browser: Document) -> None:
        if not await self._admitted(url):
            return
        # Waiting for the host's pacing slot is not the host's answer time.
        async with RequestBudget(self.config.timeout_s * 2, exclude_queue=True) as budget:
            plain = await self._plain(url, options, budget.deadline, fetch_sheets=True)
        await self._record(url, browser, plain)

    async def _record(self, url: str, browser: Document, plain: PlainRead) -> None:
        if _empty_in_both(plain, browser):
            # An empty result a script may fill in says nothing about the host either way: a read
            # that gave up on the page's data request would otherwise "agree" with the markup.
            log.info("HTTP-first comparison: %s empty result, no record", host_of(url))
            return
        if unanswered(plain.reason):
            # Nothing to compare: a slow minute or one long page must not undo the agreements.
            log.info("HTTP-first comparison: %s %s, no record", host_of(url), plain.reason)
            return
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

    async def _plain(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        share: float = 0.5,
        *,
        fetch_sheets: bool = False,
    ) -> PlainRead:
        if (turns := plain_turns.get()) is not None:
            async with turns.take() as turn:
                if not await turn.clear():
                    return PlainRead(None, None, "no_time")  # not asked: Chrome reads the page
                plain = await self._asked(url, options, deadline, share, fetch_sheets=fetch_sheets)
                turn.passed = plain.document is not None
        else:
            plain = await self._asked(url, options, deadline, share, fetch_sheets=fetch_sheets)
        self._note(url, plain)
        return plain

    async def _asked(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        share: float = 0.5,
        *,
        fetch_sheets: bool = False,
        only: Callable[[bytes], bool] | None = None,
        copy: bool = False,
    ) -> PlainRead:
        started = time.monotonic()
        fetched = await self._fetch(url, deadline, share, COPY_S if copy else None)
        if isinstance(fetched, str):
            return PlainRead(None, None, fetched)
        if reason := plain_verdict(fetched) or (
            None if await self._landed_here(fetched.final_url, url, options) else "other_host"
        ):
            if refusal(reason) and not copy:
                if checking_page_date.get():
                    self._date_refusals.refused(url)
                else:
                    self.refusals.refused(url)
            return PlainRead(fetched, None, reason)
        if only is not None and not await asyncio.to_thread(only, fetched.body):
            return PlainRead(fetched, None, "not_whole")
        keeps_record = copy or checking_page_date.get()
        return await self._extracted(
            url,
            options,
            deadline,
            fetched,
            started,
            fetch_sheets=fetch_sheets,
            record=not keeps_record,
        )

    async def _first_response(
        self, url: str, options: ScrapeOptions, deadline: float, raw: RawResource
    ) -> Document | None:
        """The page read from the response Chrome received, under the checks of a plain one."""
        if plain_verdict(raw) or not await self._landed_here(raw.final_url, url, options):
            return None
        read = await self._extracted(
            url, options, deadline, raw, time.monotonic(), fetch_sheets=False, record=False
        )
        return read.document

    async def _extracted(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        fetched: RawResource,
        started: float,
        *,
        fetch_sheets: bool,
        record: bool,
    ) -> PlainRead:
        """A response that may stand for the page, read and checked. `record` lets a template
        served for the page count against its host."""
        extracting = time.monotonic()
        linked = await self._linked_sheets(fetched, deadline, fetch=fetch_sheets)
        try:
            document = await asyncio.to_thread(read_plain, fetched, options, linked)
        except (ValueError, RecursionError) as exc:
            return PlainRead(fetched, None, f"extract_{type(exc).__name__}")
        if reason := document_verdict(document):
            if reason == SHELL and record:
                await self._distrust(url)
            return PlainRead(fetched, None, reason)
        if scripted_empty(fetched, document):
            return PlainRead(fetched, None, EMPTY_SHELL)
        if not fetch_sheets and not checking_page_date.get():
            # Someone waits for this reading; a comparison needs the main text only.
            document = await asyncio.to_thread(
                with_outside_text,
                document,
                options,
                lambda view: read_plain(fetched, view, linked),
            )
        timed = document.diagnostics.model_copy(
            update={
                "navigation_ms": int((extracting - started) * 1000),
                "extraction_ms": int((time.monotonic() - extracting) * 1000),
            }
        )
        return PlainRead(fetched, document.model_copy(update={"diagnostics": timed}), "")

    async def _landed_here(self, final_url: str, url: str, options: ScrapeOptions) -> bool:
        """Whether the plain request ended on the asked site, on a name plain HTTP may read."""
        if host_of(final_url) == host_of(url):
            return True
        # A pass or a login rule can be kept for one of the two names only.
        return same_site_host(final_url, url) and await self.eligible(final_url, options)

    async def _linked_sheets(
        self, fetched: RawResource, deadline: float, *, fetch: bool
    ) -> tuple[str, ...]:
        """What the page's style sheets hide, from the plain client the page itself came by.

        Only a background comparison, which no one waits for, fetches a sheet; a read someone
        waits for applies the sheets comparisons already fetched (sheets.py).
        """
        # A date probe reads a dateline, which no style sheet changes.
        if self._client is None or checking_page_date.get():
            return ()
        return await self._sheets.read(self._client, fetched, deadline, fetch=fetch)

    async def _distrust(self, url: str) -> None:
        """A template served for a page says the host's plain responses are not its pages.

        Whatever the browser then reads, and in every read that asks (an evidence stand-in,
        a rescue, a comparison), the host's record is reset: it must earn trust again.
        """
        record = await self.store.compared(url, False, self.config.agreements)
        log.info("HTTP-first: %s served a page template; trusted=%s", host_of(url), record.trusted)

    async def _fetch(
        self, url: str, deadline: float, share: float, limit_s: float | None = None
    ) -> RawResource | str:
        """The response, or why there is none, in `share` of the time left at most.

        Half by default: a trusted host's page that fails here still needs the browser.
        """
        left = request_deadline(deadline) - time.monotonic()
        seconds = min(self.config.timeout_s if limit_s is None else limit_s, left * share)
        if seconds < 1:
            return "no_time"
        if (call := asked_ahead.get()) is not None and (ahead := call.take(url)) is not None:
            answer = await self._answered_ahead(ahead, seconds)
            if answer != NOT_ASKED:
                return answer
        return await self._ask(url, seconds)

    async def _answered_ahead(self, ahead: Ahead, seconds: float) -> RawResource | str:
        """The answer to a request sent before this read began (ahead.py)."""
        assert ahead.task is not None
        leaving = asyncio.create_task(_pass_on(ahead.sent, plain_sent.get()))
        try:
            async with asyncio.timeout(seconds):
                return await ahead.task
        except TimeoutError as exc:
            return f"{NO_RESPONSE}{type(exc).__name__}"
        finally:
            leaving.cancel()

    async def ask_ahead(self, ahead: Ahead, options: ScrapeOptions) -> RawResource | str:
        """One plain request for a page a call may read, under the page's own rules."""
        if self.refusals.recent(ahead.url) or not await self.eligible(ahead.url, options):
            return NOT_ASKED
        plain_sent.set(ahead.sent)  # this task's own context
        urgent.set(True)
        return await self._ask(ahead.url, self.config.timeout_s)

    async def _ask(self, url: str, seconds: float) -> RawResource | str:
        if self._client is None:
            self._client = plain_client(self.gate)
        budget = current_budget.get()
        try:
            async with RequestBudget(seconds, exclude_queue=bool(budget and budget.exclude_queue)):
                return await self._client.fetch(url, timeout=seconds)
        except asyncio.CancelledError:
            raise
        except BodyTooLarge:
            return TOO_LARGE
        except (TimeoutError, httpx.TransportError) as exc:
            return f"{NO_RESPONSE}{type(exc).__name__}"
        except Exception as exc:
            # Denied redirects and bodies that are not a page: the browser reads it.
            return f"fetch_{type(exc).__name__}"
