"""The page reads of one `evidence` call: one wall-clock deadline, nothing left running.

docs/DESIGN.md section 10, Evidence for a question. The call names its results in rank
order and how many pages to read. The first that many are read at once through the engine,
each as a glance under batch pacing, with the paid fallback refused. A page HTTP first may
ask is asked over plain HTTP at once, and rendered if that request may not answer
(engine/http_first/stand_in.py). A render is a page's reading, and so is a reading the ladder
answers without one (a file, a site API, a trusted host, the cache); so is a plain reading
that passed the checks, at once when no render was started, else once the preference window
has passed and the render is not back.

The results below the first `pages` are spares ([evidence_spares]). A read that ends
without a usable reading gives its place to the next result, and a page with neither a
reading nor a passing plain reading `after_s` after its read began gets the next result read
beside it, once its plain request has ended without one or when it is not asked over plain
HTTP; a page whose plain request is still on its way gets one at `pending_after_s`. The
call returns once it holds `pages` readings (`[evidence_enough] readings` for a client that
asks for an earlier reply) and its first results have ended or had their time (`first_kept_s`,
`later_kept_s`; the first also waits for the second and third), or when nothing is left
running; a page still being read then is given up and reads as not read in time. It never
waits past its deadline, counted on the wall clock from when the call began, queue time
included. Then, or when the caller goes away, every read still running is cancelled.

A read that lands on another result's address (a redirect) is that page: the later-ranked of
the two is a copy, its read is cancelled and the next result takes its slot. Two results are
the same page only when they ask a server for the same thing (`result_copies.request_key`): an
address that merely looks like another's (the other order of a repeated parameter, a `.md`
twin) can show other content, and a caller who named it wants it read. A listing's likely
copies are left out before the reads (`result_copies.collapse_noted`).
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal

from hearth.answers.evidence.bodies import ReadPriority
from hearth.config import EvidenceEnoughSettings, EvidenceSparesSettings
from hearth.engine.http_first.ahead import AskedAhead, asked_ahead
from hearth.engine.http_first.stand_in import SOURCE
from hearth.engine.ladder.sibling_refusals import HostRefusals, host_refusals
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.ports import ScrapeEngine
from hearth.reading.focus import TABLE_RESULT_LIMIT, Focus, current_focus, table_url
from hearth.reading.timing import HOST_QUEUE, NOT_STARTED, READER_QUEUE, ReadTiming, timing_scope
from hearth.reading.window import NAMED_PACING_S, TOP, Standing, named_until, waited_for
from hearth.request_context import copy_wait, current_job, glancing, host_place, standing_in
from hearth.search.result_copies import page_key, request_key

log = logging.getLogger(__name__)
# Plain readings standing in are taken this long before the deadline, so that they come back
# through the ladder and the daemon's reply before it.
NEED_MARGIN_S = 0.3
# A read is started in place of another (a copy, a failed page) or beside one (a spare) only
# while one plain request still fits (HTTP first asks only with a second or more left).
REPLACE_MIN_S = 1.5
# A reading that ends the call is picked from by the reply itself, a moment later.
PICK_AFTER_S = 0.01

type _End = Literal["enough_sources", "timeout"]

type AfterPublic = Callable[[str, ScrapeOptions, Document, float], Awaitable[Document]]


@dataclass(frozen=True, slots=True)
class PageRead:
    """One result of the call: its reading, or why it has none."""

    url: str
    document: Document | None  # None: a copy, or a result below the pages read
    copy_of: int | None = None  # the index of the result whose page this one is
    read_s: float | None = None  # when its reading was in hand, from the call's start


class _Page:
    """One result's reads; the engine's HTTP-first path sees it as a `StandIn`, a host's
    queues as a `HostPlace`, a search for its copy as a `CopyWait`."""

    def __init__(self, call: ReadSet, index: int, url: str) -> None:
        self.call, self.index, self.url = call, index, url
        self.priority = ReadPriority.SECONDARY
        self.task: asyncio.Task[Document] | None = None
        self.copy_of: int | None = None
        self.offered: str | None = None  # the final URL of a passing plain reading
        self.offered_at: float | None = None
        self.started_at: float | None = None
        self.timing = ReadTiming()
        self.done_at: float | None = None
        self.expired: Document | None = None
        self.public: Document | None = None
        self.public_at: float | None = None
        self.no_plain = False  # no passing plain reading will come (stand_in.py)
        self.spared = False  # a spare was started beside it
        self.copy_search = False  # refused by its site; only a copy is still looked for
        self.watchers: list[Callable[[], None]] = []

    @property
    def deadline(self) -> float:
        return self.call.deadline

    def offer(self, final_url: str) -> None:
        self.offered, self.offered_at = final_url, self.call.clock()
        self.call.changed.set()

    def declined(self) -> None:
        self.no_plain = True
        self.call.changed.set()
        self.moved()

    def key(self, *, urgent: bool) -> tuple[int, ...]:
        """Its place at a host's queues (host_order.py): by rank, primary listings first as
        they are read. A page begun before the order is known has no rank yet."""
        return (0, -self.priority, self.index if self.index >= 0 else 99)

    def rendering(self) -> _Render:
        return _Render(self)

    def watch(self, wake: Callable[[], None]) -> Callable[[], None]:
        self.watchers.append(wake)
        return partial(self.watchers.remove, wake)

    def moved(self) -> None:
        """Its key may have changed: requests waiting at its hosts look again."""
        for wake in tuple(self.watchers):
            wake()

    async def needed(self) -> None:
        await self.call.needed.wait()

    @contextmanager
    def searching(self) -> Iterator[asyncio.Event]:
        self.copy_search = True
        self.call.changed.set()
        try:
            yield self.call.copies_unwanted
        finally:
            self.copy_search = False

    def track(self, work: asyncio.Future[Any]) -> None:
        self.call.track(work)

    @property
    def running(self) -> bool:
        return (
            self.task is not None
            and not self.task.done()
            and self.copy_of is None
            and self.expired is None
        )

    @property
    def read(self) -> bool:
        """Its read ended with a usable reading."""
        task = self.task
        if self.copy_of is not None or self.expired is not None or task is None:
            return False
        if not task.done() or task.cancelled():
            return False
        return task.exception() is None and task.result().ok

    @property
    def stand_in(self) -> bool:
        """Its reading is the plain one, standing in for a render."""
        task = self.task
        return self.read and task is not None and task.result().meta.get("html_source") == SOURCE

    def expire(self) -> None:
        """Stop an ineligible read while other pages continue past the original deadline."""
        if self.task is None or self.copy_of is not None or self.expired is not None:
            return
        self.expired = _unread(self.url, "timeout", self.timing)
        if not self.task.done():
            self.task.cancel()
            self.track(self.task)

    def final_url(self) -> str | None:
        """Where the page's read landed, as soon as either reading says."""
        if self.expired is not None:
            return None
        task = self.task
        if task is not None and task.done() and not task.cancelled() and not task.exception():
            return task.result().final_url
        return self.public.final_url if self.public is not None else self.offered


class _Render:
    """A page as its render's requests see it: while a plain reading may still stand in for
    the render, the render goes after the call's other requests of its host, as every render
    did before; once it is the page's only reading, it goes by rank."""

    def __init__(self, page: _Page) -> None:
        self.page = page

    @property
    def call(self) -> object:
        return self.page.call

    def key(self, *, urgent: bool) -> tuple[int, ...]:
        first, *place = self.page.key(urgent=urgent)
        return (first if urgent or self.page.no_plain else 1, *place)

    def watch(self, wake: Callable[[], None]) -> Callable[[], None]:
        return self.page.watch(wake)

    def rendering(self) -> _Render:
        return self


class ReadSet:
    def __init__(  # noqa: PLR0913 - per-call reading policy
        self,
        engine: ScrapeEngine,
        urls: Sequence[str],
        *,
        pages: int,
        deadline: float,
        prefer_until: float,
        spares: EvidenceSparesSettings | None = None,
        enough: EvidenceEnoughSettings | None = None,
        after_public: AfterPublic | None = None,
        table_query: str | None = None,
        extend_s: float = 0,
        named: bool = False,
    ) -> None:
        """`extend_s`: how long the call may wait past `deadline` for its first results still
        coming; `named`: the pages are the caller's, each read whatever hearth's own queues
        cost it (read_window.py)."""
        self._engine = engine
        self._extend_s, self._named = extend_s, named
        self._extending = self._top_wait = False  # past the original deadline
        self._base: float | None = None  # the original deadline, once past it
        self.extended = 0
        self._table_query = table_query
        self._after_public = after_public
        self.deadline, self._prefer_until = deadline, min(prefer_until, deadline - NEED_MARGIN_S)
        self._spares = spares or EvidenceSparesSettings()
        # Readings that end the call once its first results have ended; `pages` by default.
        self._need = min(enough.readings, pages) if enough else pages
        self._pages: list[_Page] = []
        self._set_order(urls)
        self._slots = pages
        self.clock_loop = asyncio.get_running_loop()
        self.clock = self.clock_loop.time
        self._started = self.clock()
        # How long into its read a kept result is waited for once the call holds enough
        # readings: the first result and primary listings, then the others; to the deadline
        # by default.
        self._first_s = enough.first_kept_s if enough and enough.first_kept_s else math.inf
        self._later_s = enough.later_kept_s if enough and enough.later_kept_s else math.inf
        self.changed, self.needed = asyncio.Event(), asyncio.Event()
        self.copies_unwanted = asyncio.Event()
        self._unwinding: set[asyncio.Future[Any]] = set()
        self._refusals = HostRefusals()
        # Told of each reading while other pages are still awaited (compose.begin_picking).
        self.on_read: Callable[[Document], None] | None = None
        self.ended = False
        # Plain requests sent before the order was known (early_reads.py).
        self.asked: AskedAhead | None = None

    def _set_order(self, urls: Sequence[str]) -> None:
        self._pages = [_Page(self, i, url) for i, url in enumerate(urls)]
        first: dict[str, int] = {}
        for page in self._pages:
            # An address that repeats an earlier request is never read again (result_copies.py).
            page.copy_of = first.setdefault(request_key(page.url), page.index)
            if page.copy_of == page.index:
                page.copy_of = None

    def _read_order(self) -> list[_Page]:
        return sorted(
            (page for page in self._pages if page.copy_of is None),
            key=lambda page: -page.priority,
        )

    def _first_pages(self) -> list[_Page]:
        return self._read_order()[: self._slots]

    def track(self, work: asyncio.Future[Any]) -> None:
        """Work of this call that was given up and is still ending (closing a page)."""
        if not work.done():
            self._unwinding.add(work)
            work.add_done_callback(self._unwinding.discard)

    def unwinding(self) -> int:
        """How much of this call's work has not ended yet."""
        return sum(not work.done() for work in self._unwinding)

    def counts(self) -> dict[str, int]:
        """For the request log: results started (copies left out), spares, pages given up."""
        tasks = [p.task for p in self._pages if p.copy_of is None and p.task is not None]
        return {
            "started": len(tasks),
            "spares": sum(page.spared for page in self._pages),
            "given_up": sum(not task.done() or task.cancelled() for task in tasks),
            # Present when the call read past its deadline (read_window.py).
            **({"extended": self.extended} if self.extended else {}),
        }

    async def read(self) -> tuple[PageRead, ...]:
        """Every result in order: its reading, or none; cancelled work ends in the background."""
        first = self._first_pages()
        # Pages begun before the order was known (early_reads.py) already have their read.
        for _ in range(sum(page.task is None for page in first)):
            self._start_next()
        try:
            unfinished = await self._run()
        finally:
            self.ended = True
            # Enough readings, the deadline, or the caller went away: nothing of this call
            # goes on reading.
            for page in self._pages:
                if page.task is not None and not page.task.done() and page.expired is None:
                    page.task.cancel()
                    self.track(page.task)
        # Every requested rank needs a receipt even if it never started. Include any
        # intervening ranks when a lower result began early or took a spare slot.
        last = max((p.index for p in self._pages if p.task and p.copy_of is None), default=-1)
        last = max(last, max((page.index for page in first), default=-1))
        return tuple(self._result(page, last, unfinished) for page in self._pages)

    async def _run(self) -> _End:
        while True:
            self.changed.clear()
            now = self.clock()
            # A delayed wake can already be past both the original and extended deadlines.
            while now >= self.deadline and self._extend_deadline():
                pass
            expired = now >= self.deadline
            self._find_copies()
            self._leave_copy_searches()
            if now >= self._prefer_until:
                # The preference window has passed (or the deadline is near): a passing plain
                # reading in hand stands in at once for a page still rendering, and its render
                # stops. Letting it render on while another page held the call open read no
                # more pages and was no faster (59 general questions, 2026-11-19: 4.42 pages
                # and 4.47 s at the median against 4.41 and 4.37 s).
                self.needed.set()
            if expired:
                return "timeout"
            # A primary listing is also waited for while its render may still replace a
            # plain reading in hand.
            primary = any(
                page.priority and page.running and now < self._keep_until(page)
                for page in self._pages
            )
            if not primary and self._enough(now):
                # The plain readings in hand stand in rather than being given up with the rest.
                self.needed.set()
                if not any(page.running and page.offered for page in self._pages):
                    return "enough_sources"
            else:
                self._refill(now)
            running = [page for page in self._pages if page.running]
            if not running:
                return "timeout"
            changed = asyncio.ensure_future(self.changed.wait())
            try:
                tasks = {page.task for page in running if page.task is not None}
                await asyncio.wait(
                    {*tasks, changed},
                    timeout=max(0.0, self._wake(now) - now),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                changed.cancel()

    def _leave_copy_searches(self) -> None:
        """A refused page's copy is waited for while another page is still being read, and
        with no page read at all; after that the call replies without it."""
        if all(page.copy_search for page in self._pages if page.running) and any(
            page.read and page.task is not None and not page.task.result().meta.get("read_instead")
            for page in self._pages
        ):
            self.copies_unwanted.set()

    def _extend_deadline(self) -> bool:
        """At the deadline: whether to wait longer for some reads, ending the others."""
        if self._named:
            return self._named_more()
        if not self._extend_s or self._extending:
            return False
        results = self._read_order()
        standing = [
            Standing(p.running, p.read or (p.running and p.offered is not None)) for p in results
        ]
        waited = {results[place] for place in waited_for(standing, pages=self._slots)}
        # Enough secondary readings cannot spend the default extension in the owner's place.
        waited.update(p for p in results[: self._slots] if p.priority and p.running)
        if not waited:
            return False
        for page in self._pages:
            if page.running and page not in waited:
                page.expire()  # a lower-ranked straggler extends nothing
        log.info(
            "Evidence read: waiting up to %.1f s more for %d of the first results",
            self._extend_s,
            len(waited),
        )
        self._extending = self._top_wait = True
        self.extended = 1
        self.deadline += self._extend_s
        return True

    def _named_more(self) -> bool:
        """Pages the caller named: each keeps the time it waited in hearth's own queues."""
        if self._base is None:
            self._base = self.deadline
        now, ends = self.clock(), []
        for page in self._pages:
            if not page.running:
                continue
            until = named_until(
                self._base, page.timing.queue.seconds, same_host=self._same_host(page)
            )
            if until <= now:
                page.expire()
            else:
                ends.append(until)
        if not ends:
            return False
        self._extending, self.extended = True, 1
        self.deadline = min(ends)  # looked at again then: a page still queued has more
        return True

    def _same_host(self, page: _Page) -> int:
        host = page_key(page.url)[0]
        return sum(page_key(p.url)[0] == host for p in self._pages if p.copy_of is None)

    def _beyond(self, page: _Page) -> float:
        """Engine time past the deadline for a read the call may wait longer for; the call
        still ends it at the deadline unless it grants that time."""
        if self._named:
            return self._same_host(page) * NAMED_PACING_S
        if self._extend_s and (page.index < 0 or page.priority or page in self._read_order()[:TOP]):
            return self._extend_s
        return 0.0

    def _holding(self) -> bool:
        """Past the deadline for the first results: only their end ends the call."""
        return self._top_wait and any(page.running for page in self._pages)

    def _kept(self) -> set[int]:
        """The first results and primary listings, waited for and given no spare until
        `_keep_until`.

        With `later_kept_s` set, a kept result after the first is kept that long into its
        read: replayed on stored readings, it took the 90th percentile of 100 calls from 4.8
        and 5.6 s to 2.6 and 2.7 s with as many answers and first results read
        (docs/DESIGN.md section 10, Enough readings).
        """
        now = self.clock()
        return {
            page.index
            for place, page in enumerate(self._read_order())
            if (place < self._spares.keep_first or page.priority) and now < self._keep_until(page)
        }

    def _keep_until(self, page: _Page) -> float:
        if page.started_at is None:
            return math.inf
        if page.priority:
            return page.started_at + self._first_s
        if page is not self._read_order()[0]:
            return page.started_at + self._later_s
        return math.inf if self._next_coming() else page.started_at + self._first_s

    def _next_coming(self) -> bool:
        """Whether the second or third result may still bring a reading; the first result is
        not given up before that (2026-11-19: the third held the only answer)."""
        now = self.clock()
        return any(
            page.running
            and page.offered is None
            and not (place < self._spares.keep_first and now >= self._keep_until(page))
            for place, page in enumerate(self._read_order()[1:3], 1)
        )

    def _enough(self, now: float) -> bool:
        """Whether the call holds enough readings and may give up the reads still running.

        A plain reading counts once the preference window has passed, whether its render
        still runs or was never started (stand_in.py): counted sooner, it would end the call
        before renders the window waits for.
        """
        if self._holding():
            return False
        windowed = now >= self._prefer_until
        counted = self._counted()
        held = sum(page.read and (windowed or not page.stand_in) for page in counted)
        if windowed:
            held += sum(page.running and page.offered is not None for page in counted)
        if held < self._need:
            return False
        kept = self._kept()
        return not any(
            page.running and page.offered is None for page in self._pages if page.index in kept
        )

    def _counted(self) -> list[_Page]:
        """The pages whose readings can be enough to end the call."""
        return self._pages

    def _refill(self, now: float) -> None:
        """Start the next results in place of reads that ended unread, and beside slow ones."""
        if self._extending or self.deadline - now < REPLACE_MIN_S:
            return
        cap = self._slots + self._spares.running
        while self._running() < cap and self._held() + self._running() < self._slots:
            if not self._start_next():
                return
        if self._held() >= self._slots:
            return  # with enough readings in hand the call waits only for results it keeps
        kept = self._kept()
        for page in self._pages:
            if self._running() >= cap:
                return
            if self._slow(page, now) and page.index not in kept and self._start_next():
                page.spared = True

    def _slow(self, page: _Page, now: float) -> bool:
        return (due := self._due(page)) is not None and now >= due

    def _due(self, page: _Page) -> float | None:
        """When a page with nothing in hand may get a spare beside it.

        `after_s` into its read once no plain reading can come; a plain request still on its
        way is waited for until `pending_after_s`. On one documentation host, where plain
        requests queue behind each other, spares beside such pages at `after_s` displaced
        three gold pages of 48 (site questions, 2026-11-19).
        """
        if not page.running or page.spared or page.offered is not None or page.started_at is None:
            return None
        wait = self._spares.after_s if page.no_plain else self._spares.pending_after_s
        return page.started_at + wait if wait else None

    def _held(self) -> int:
        return sum(page.read for page in self._pages)

    def _running(self) -> int:
        return sum(page.running for page in self._pages)

    def _wake(self, now: float) -> float:
        """The next moment the call has something to decide without a read ending."""
        wake = self._prefer_until if now < self._prefer_until else self.deadline
        kept = self._kept()
        for index in kept:
            if (until := self._keep_until(self._pages[index])) > now:
                wake = min(wake, until)
        for page in self._pages:
            # A page already due that got no spare (the caps) is looked at again when a read
            # ends or a plain request answers.
            if page.index not in kept and (due := self._due(page)) is not None and due > now:
                wake = min(wake, due)
        return min(wake, self.deadline)

    def _start_next(self) -> bool:
        own = sum(page.task is not None and page.copy_of is None for page in self._pages)
        page = next((p for p in self._read_order() if p.task is None), None)
        now = self.clock()
        left = self.deadline - now
        if page is None or left <= 0 or own >= self._slots + self._spares.extra:
            return False
        page.started_at = now
        self._launch(page, left)
        return True

    def _launch(self, page: _Page, left: float) -> None:
        """Start a page's read: batch pacing, a glance, the page as its own stand-in."""
        if page.started_at is None:
            page.started_at = self.clock()  # Early reads can launch before the results are ordered.
        left += self._beyond(page)
        context = contextvars.copy_context()
        # Batch pacing, as the one-page batches before this call; glances; and this page's
        # stand-in, which also makes the page's limit the call's wall clock (router.py).
        context.run(current_job.set, "batch")
        context.run(glancing.set, True)
        context.run(standing_in.set, page)
        context.run(copy_wait.set, page)
        context.run(host_place.set, page)
        context.run(timing_scope.set, page.timing)
        context.run(asked_ahead.set, self.asked)
        # One host's certain refusal answers its other pages in this call (sibling_refusals.py).
        context.run(host_refusals.set, self._refusals)
        if self._table_query and table_url(page.url):
            context.run(
                current_focus.set, Focus(self._table_query, TABLE_RESULT_LIMIT, self.clock() + left)
            )
        options = ScrapeOptions(timeout_s=min(left, 120), fallback=False)
        page.task = asyncio.create_task(self._read_page(page, page.url, options), context=context)

    async def _read_page(self, page: _Page, url: str, options: ScrapeOptions) -> Document:
        try:
            # Tasks can sit in the event-loop queue before the engine starts its clock.
            assert page.started_at is not None
            remaining = page.started_at + options.budget_s - self.clock()
            if remaining <= 0:
                return _unread(url, "timeout", page.timing)
            options = options.model_copy(update={"timeout_s": min(remaining, 120)})
            public = await self._engine.scrape(url, options)
            if self._after_public is None:
                return public
            # Keep the public answer if the optional read runs out of time or fails.
            page.public, page.public_at = public, self.clock()
            self.changed.set()
            return await self._after_public(url, options, public, self.deadline)
        finally:
            page.done_at = self.clock()
            if self.on_read is not None and page.copy_of is None and page.expired is None:
                self.clock_loop.call_later(PICK_AFTER_S, self._picked_up, page)

    def _picked_up(self, page: _Page) -> None:
        if not self.ended and page.read and page.task is not None and self.on_read is not None:
            self.on_read(page.task.result())

    def _find_copies(self) -> None:
        """A read that landed on another result's page makes the later-ranked one a copy."""
        landed = {
            page.index: request_key(final)
            for page in self._pages
            if page.copy_of is None and (final := page.final_url()) is not None
        }
        for index, key in landed.items():
            for other in self._pages:
                if other.index == index or other.copy_of is not None or other.expired is not None:
                    continue
                if key in (request_key(other.url), landed.get(other.index)):
                    keep, copy = sorted(
                        (index, other.index), key=lambda i: (-self._pages[i].priority, i)
                    )
                    self._copy(copy, keep)
                    if self._pages[index].copy_of is not None:
                        break

    def _copy(self, later: int, earlier: int) -> None:
        """Its slot is refilled with the next result while the time allows (`_refill`)."""
        page = self._pages[later]
        if page.copy_of is not None:
            return
        page.copy_of = earlier
        log.info("Evidence read: result %d is the page of result %d", later + 1, earlier + 1)
        if page.task is not None and not page.task.done():
            page.task.cancel()
            self.track(page.task)

    def _result(self, page: _Page, last: int, unfinished: _End) -> PageRead:
        if page.copy_of is not None:
            return PageRead(page.url, None, page.copy_of)
        task = page.task
        if page.expired is not None or task is None:
            unread = page.expired or (
                _unread(page.url, NOT_STARTED) if page.index <= last else None
            )
            return PageRead(page.url, unread)
        if not task.done() or task.cancelled():
            # Not read by the deadline, or given up once the call held enough readings.
            if page.public is None:
                kind = "timeout" if task.cancelled() else unfinished
                return PageRead(page.url, _unread(page.url, kind, page.timing))
            document, at = page.public, page.public_at
        elif (failure := task.exception()) is not None:
            log.warning("Evidence page read failed (%s)", type(failure).__name__)
            if page.public is None:
                return PageRead(page.url, _unread(page.url, "error"))
            document, at = page.public, page.public_at
        else:
            document, at = task.result(), page.done_at
        if document.block and document.block.kind == "timeout":
            if queued := page.timing.unrequested():
                return PageRead(page.url, _unread(page.url, queued))
            document = document.model_copy(
                update={"meta": {**document.meta, "timeout_timing": page.timing.detail()}}
            )
        if document.meta.get("html_source") == SOURCE:
            at = page.offered_at
        return PageRead(
            page.url, document, read_s=None if at is None else round(at - self._started, 3)
        )


def _unread(url: str, kind: str, timing: ReadTiming | None = None) -> Document:
    if timing and kind in {"timeout", "enough_sources"}:
        kind = timing.unrequested() or kind
    detail = timing.detail() if timing and kind == "timeout" else ""
    evidence = {
        "enough_sources": "The call had enough sources.",
        NOT_STARTED: "The read window ended before hearth asked.",
        HOST_QUEUE: "Hearth did not ask yet while waiting for host admission (including pacing).",
        READER_QUEUE: "Hearth did not ask yet because its readers were busy.",
    }.get(kind, f"Read timed out ({detail})" if detail else kind)
    return Document(
        url=url,
        final_url=url,
        status="error",
        error=evidence,
        block=BlockInfo(kind=kind, evidence=evidence, suggestion="Read this page on its own."),
        meta={"timeout_timing": detail} if detail else {},
        fetched_at=datetime.now(UTC),
    )
