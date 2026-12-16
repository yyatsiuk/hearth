"""Per-scrape active time: admission waits can pause, network and parsing do not."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar, Token
from types import TracebackType
from typing import Any

from hearth.models import READ_WALL_S, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import DispatchLease, Gatekeeper
from hearth.reading.timing import ReadTiming, host_wait_deadline, timing_scope
from hearth.request_context import current_job, glancing, standing_in

current_budget: ContextVar[RequestBudget | None] = ContextVar("hearth_budget", default=None)


# In the Dec 4 single-read load test the quickest complete page took 0.326 s
# from its Chrome GET to its reply. Below 0.3 s, skip setup and report never-started.
# Navigation already stops at the default 2.5 s reserve. This floor additionally
# prevents navigation only for timeout_s < 1.5, where the 20% reserve is below 0.3 s.
_MIN_PAGE_START_S = 0.3


class RequestBudget:
    def __init__(
        self,
        seconds: float,
        *,
        exclude_queue: bool,
        ceiling_s: float | None = None,
        wall_deadline: float | None = None,
        probe: bool = False,
        deadline_bound: bool = False,
    ) -> None:
        self.exclude_queue = exclude_queue
        # A probe gives up after its own short limit, which says nothing about the site.
        self.probe = probe
        # Optional work whose time the read's deadline cut below its own limit; when it
        # runs out, the read lost part of what a longer read would have.
        self._deadline_bound = deadline_bound
        # Set on every enclosing budget when such work ran out (lost_to_deadline).
        self.lost_optional = False
        # A finished reading (engine/result.py): the reply if the deadline interrupts what
        # follows it, such as a slow cache write. Without it the caller got a timeout error.
        self.in_hand: Any = None
        self._parent = current_budget.get()
        self.timing: ReadTiming = (
            self._parent.timing if self._parent else timing_scope.get() or ReadTiming()
        )
        self._token: Token[RequestBudget | None] | None = None
        self._remaining = seconds
        self._paused = 0
        self._started = asyncio.get_running_loop().time()
        self.wall_deadline: float | None = wall_deadline
        if self._parent is not None and self._parent.wall_deadline is not None:
            self.wall_deadline = (
                self._parent._bounded(wall_deadline)
                if wall_deadline is not None
                else self._parent.wall_deadline
            )
        self._timeout = asyncio.timeout_at(self._bounded(self._started + seconds))
        self._queue_s = 0.0
        self._queue_start = 0.0
        self._ceiling_s = ceiling_s

    @classmethod
    def for_page(cls, options: ScrapeOptions) -> RequestBudget:
        job = current_job.get()
        ceiling = options.timeout_s or READ_WALL_S
        if job == "scrape" and not glancing.get() and standing_in.get() is None:
            end = asyncio.get_running_loop().time() + ceiling
            if (timing := timing_scope.get()) and timing.call_deadline is not None:
                end = min(timing.call_deadline, end)
            budget = cls(options.budget_s, exclude_queue=True, ceiling_s=ceiling, wall_deadline=end)
        else:
            # Batch and crawl pause while queued. Evidence retains its enclosing call's deadline.
            bulk = job in {"crawl", "batch"} and standing_in.get() is None
            budget = cls(options.budget_s, exclude_queue=bulk, ceiling_s=ceiling)
        # A search distinguishes expiration of its page allowance from a transport timeout.
        if timing := timing_scope.get():
            timing.page_timeout = budget._timeout
        return budget

    def _bounded(self, when: float) -> float:
        return min(when, self.wall_deadline) if self.wall_deadline is not None else when

    def check_wall(self) -> None:
        # A permit and the timer can become ready on the same event-loop turn.
        if (
            self.wall_deadline is not None
            and asyncio.get_running_loop().time() >= self.wall_deadline
        ):
            raise TimeoutError("Read timed out")

    def check_browser_start(self) -> None:
        """Decline setup or report never-started below the wall floor (see _MIN_PAGE_START_S)."""
        if (
            self.wall_deadline is not None
            and self.wall_deadline - asyncio.get_running_loop().time() < _MIN_PAGE_START_S
        ):
            self.timing.no_time_to_navigate = True
            raise TimeoutError("Read timed out")

    @property
    def deadline(self) -> float:
        when = self._timeout.when()
        if when is None or (self._paused and self.exclude_queue):
            return self._bounded(asyncio.get_running_loop().time() + self._remaining)
        return when

    @property
    def host_deadline(self) -> float:
        """How long the whole page can wait for a Retry-After, across optional readers."""
        if self._parent is not None:
            return self._parent.host_deadline
        if self.wall_deadline is not None:
            return self.wall_deadline
        # A batch excludes queue time from page budgets, but has a hard wall-clock end.
        if self.exclude_queue and self.timing.call_deadline is not None:
            return self.timing.call_deadline
        evidence = standing_in.get()
        return min(self.deadline, evidence.deadline) if evidence else self.deadline

    @property
    def active_s(self) -> float:
        now = asyncio.get_running_loop().time()
        queued = self._queue_s + (now - self._queue_start if self._paused else 0)
        return now - self._started - queued

    @property
    def whole_read_active_s(self) -> float:
        """Include time in the ordinary reader when an optional attempt has a nested budget."""
        return self._parent.whole_read_active_s if self._parent is not None else self.active_s

    @property
    def expired(self) -> bool:
        return self._timeout.expired() or bool(self._parent and self._parent.expired)

    @property
    def _running(self) -> bool:
        # Child tasks inherit this budget and can still be cleaning up after its owner exits.
        return self._token is not None and not self._timeout.expired()

    async def __aenter__(self) -> RequestBudget:
        self.check_wall()
        await self._timeout.__aenter__()
        self._token = current_budget.set(self)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        assert self._token is not None
        current_budget.reset(self._token)
        self._token = None
        if self._deadline_bound and self._timeout.expired():
            lost_to_deadline(self._parent)
        await self._timeout.__aexit__(exc_type, exc, traceback)

    def extend_to(self, seconds: float) -> None:
        """Leave at least `seconds` from now before the deadline; never shortens it."""
        if not self._running:
            return
        now = asyncio.get_running_loop().time()
        if self._ceiling_s is not None:
            queued = self._queue_s + (now - self._queue_start if self._paused else 0)
            elapsed = now - self._started - (queued if self.exclude_queue else 0)
            seconds = min(seconds, max(0, self._ceiling_s - elapsed))
        if self._paused:
            self._remaining = max(self._remaining, seconds)
        elif self.deadline < now + seconds:
            self._timeout.reschedule(self._bounded(now + seconds))

    @contextmanager
    def queued(self) -> Iterator[None]:
        if not self._running:
            yield
            return
        self._pause()
        try:
            if self._parent is None:
                yield
            else:
                with self._parent.queued():
                    yield
        finally:
            self._resume()

    @contextmanager
    def reader_queue(self) -> Iterator[None]:
        with self.timing.reader.measure(), self.queued():
            yield
            self.check_wall()

    def _pause(self) -> None:
        if not self._paused:
            now = asyncio.get_running_loop().time()
            self._remaining = max(0, self.deadline - now)
            self._queue_start = now
            if self.exclude_queue:
                self._timeout.reschedule(self.wall_deadline)
        self._paused += 1

    def _resume(self) -> None:
        self._paused -= 1
        if not self._paused:
            now = asyncio.get_running_loop().time()
            self._queue_s += now - self._queue_start
            if self.exclude_queue and self._running:
                self._timeout.reschedule(self._bounded(now + self._remaining))


def lost_to_deadline(budget: RequestBudget | None = None) -> None:
    """Optional work of the current read ran out of the time its deadline left it.

    A read that lost it holds less than one with more time would: a glance read so is not
    reused for a later scrape (engine/router.py).
    """
    budget = budget if budget is not None else current_budget.get()
    while budget is not None:
        budget.lost_optional = True
        budget = budget._parent


def request_deadline(fallback: float) -> float:
    budget = current_budget.get()
    return budget.deadline if budget else fallback


def check_host_pause(gate: Gatekeeper, url: str, deadline: float) -> None:
    """Before queuing a known network hop, check the time left for the whole page."""
    if isinstance(gate, PolicyGate):
        budget = current_budget.get()
        if pause := gate.cooldown_past(url, budget.host_deadline if budget else deadline):
            raise pause


@asynccontextmanager
async def network_slot(
    gate: Gatekeeper,
    url: str,
    *,
    budget: RequestBudget | None = None,
    deadline: float | None = None,
) -> AsyncIterator[DispatchLease]:
    budget = budget or current_budget.get()
    if budget:
        deadline = (
            min(deadline, budget.host_deadline) if deadline is not None else budget.host_deadline
        )
    manager = gate.network_slot(url) if isinstance(gate, PolicyGate) else _plain_slot(gate, url)
    async with AsyncExitStack() as stack:
        token = host_wait_deadline.set(deadline)
        try:
            if budget is None:
                lease = await stack.enter_async_context(manager)
            else:
                timing = budget.timing
                with timing.host_admission(url) as waiting_since, budget.queued():
                    lease = await stack.enter_async_context(manager)
                    budget.check_wall()
                if lease.admission.allowed:
                    timing.record_admission(waiting_since)
        finally:
            host_wait_deadline.reset(token)
        yield lease


@asynccontextmanager
async def _plain_slot(gate: Gatekeeper, url: str) -> AsyncIterator[DispatchLease]:
    async def acknowledge() -> None:
        pass

    async with gate.slot(url) as admission:
        yield DispatchLease(admission, acknowledge)


def dispatch_trace(lease: DispatchLease) -> Callable[[str, dict[str, object]], Awaitable[None]]:
    async def trace(event: str, info: dict[str, object]) -> None:
        # HTTPX documents these HTTP/1.1 and HTTP/2 events as completed header writes.
        if event in {"http11.send_request_headers.complete", "http2.send_request_headers.complete"}:
            await lease.acknowledge()

    return trace
