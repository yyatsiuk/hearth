"""SearXNG engine inventory, paced requests and failure reporting."""

import asyncio
import logging
import os
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

import httpx
from pydantic import ValidationError

from hearth.config import KEENABLE_ENGINE, SearchSettings
from hearth.egress.http import BoundedTransport
from hearth.models import EngineHealth, SearchOptions, SearchResponse
from hearth.policy.gate import PolicyGate
from hearth.search.forms import (
    QUEUE_LIMIT,
    EngineOutcome,
    EngineTime,
    not_started,
    usable_rows,
)
from hearth.search.fusion import EngineList
from hearth.search.health import GENERAL_ENGINES
from hearth.search.keenable import Keenable
from hearth.search.parsing import (
    ConfigPayload,
    EngineChoiceMismatch,
    SearchPayload,
    SiteFilter,
    engine_language,
    engine_queries,
    has_search_syntax,
)
from hearth.search.resting import Resting, rested

logger = logging.getLogger(__package__)
# DuckDuckGo Web and Yandex supplied the most unique top-five results in the
# recorded known-item and research searches. Keep this limited to that engine mix.
# A SearXNG not restarted since swisscows left the list still enables it; it never answers
# (searxng/settings.yml), so that mix waits as the four do.
_FAST_MIXES = frozenset({GENERAL_ENGINES, GENERAL_ENGINES | {"swisscows"}})
_FAST_CORE = frozenset({"duckduckgo web", "yandex"})
_FAST_MAJORITY = _FAST_CORE | {"yahoo"}
_FAST_MAJORITY_MIN_S = 1.35
_FAST_MAJORITY_GRACE_S = 0.30
_FAST_FOUR_GRACE_S = 0.20


# Engine selectors can also come from the caller or a custom SearXNG inventory.
# Only names in the packaged keep_only list are known diagnostic labels.
_LOG_ENGINES = frozenset(
    {
        *GENERAL_ENGINES,
        KEENABLE_ENGINE,
        "brave",
        "google",
        "quark",
        "360search",
        "sogou",
        "baidu",
        "bing news",
        "duckduckgo news",
        "brave.news",
        "google news",
        "github",
        "hackernews",
        "stackoverflow",
        "arxiv",
        "semantic scholar",
    }
)


# Set for an `evidence` call's search (daemon/evidence_answer.py): the pages its order so far
# names first have been read. With three usable answers in, the search then waits for no other
# engine: the pages the reply is made of are known and in hand.
pages_in_hand: ContextVar[asyncio.Event | None] = ContextVar("hearth_pages_in_hand", default=None)


def _log_engine(engine: str) -> str | None:
    if not engine:
        return None
    return engine if engine in _LOG_ENGINES else "other"


class SearxngBackend:
    """Inventory and engine queries share one HTTP client and one pair of query slots."""

    def __init__(
        self,
        settings: SearchSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        keenable_transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        gate: PolicyGate | None = None,
    ) -> None:
        self.settings = settings
        self.gate = gate
        self._clock = clock
        self._http = httpx.AsyncClient(
            base_url=self.settings.searxng_url.rstrip("/"),
            timeout=self.settings.timeout_s,
            headers={"X-Forwarded-For": "127.0.0.1"},
            transport=BoundedTransport(transport or httpx.AsyncHTTPTransport(trust_env=False)),
            follow_redirects=False,
            trust_env=False,
        )
        self._config: ConfigPayload | None = None
        self._config_at = float("-inf")
        self._config_lock = asyncio.Lock()
        self._query_lock = asyncio.Lock()
        self._query_slots = asyncio.Semaphore(2)
        self._next_start: float | None = None
        # Queries running or waiting for their turn, and the engines whose last answer was a
        # normal one: what `takes_both` goes by.
        self._asking = 0
        self._willing: frozenset[str] = frozenset()
        self._resting = Resting(clock)
        # Its own transport: `transport` may lead every request to hearth's SearXNG.
        self._keenable = Keenable(self._resting, transport=keenable_transport)
        # Its own slots, not SearXNG's: a fallback must not wait for a second start.
        self._keenable_slots = asyncio.Semaphore(5)

    async def close(self) -> None:
        await self._http.aclose()
        await self._keenable.close()

    def _live(self) -> SearchSettings:
        return self.gate.settings.search if self.gate else self.settings

    def disabled(self) -> tuple[str, ...]:
        """The SearXNG engines the person turned off; Keenable is `keenable_on`'s."""
        return tuple(e for e in self._live().disabled_engines if e != KEENABLE_ENGINE)

    def keenable_on(self) -> bool:
        # The variable is for tests and the processes they start: none may reach Keenable.
        off = "_HEARTH_NO_KEENABLE" in os.environ
        return not off and KEENABLE_ENGINE not in self._live().disabled_engines

    def service(self) -> str:
        """Whose listings these are, for the cache."""
        extra = f" +{KEENABLE_ENGINE}" if self.keenable_on() else ""
        return self.settings.searxng_url + extra

    def start_keenable(self, query: str, options: SearchOptions) -> asyncio.Task[EngineOutcome]:
        """The request as a task: the caller's clock runs while it waits for a slot, too."""
        return asyncio.create_task(self._ask_first(query, options))

    async def current_disabled(self) -> tuple[str, ...]:
        if self.gate and not await self.gate.refresh_policy():
            raise EngineChoiceMismatch(
                "Search configuration is unavailable. Check config.toml and retry."
            )
        return self.disabled()

    async def _ask_first(self, query: str, options: SearchOptions) -> EngineOutcome:
        async with self._keenable_slots:
            # It may have waited: the person's choice is read again before sending.
            current = not self.gate or await self.gate.refresh_policy()
            if not (current and self.keenable_on()):
                return EngineOutcome(KEENABLE_ENGINE, reason="turned off while the search waited")
            return await self._keenable.ask(query, options)

    async def enabled(
        self, categories: str | None = None, *, fresh: bool = False
    ) -> tuple[str, ...]:
        config = await self._inventory(fresh=fresh)
        config.verify_exclusions(await self.current_disabled())
        names = config.enabled(categories)
        if (categories or "general") == "general" and self.keenable_on():
            return (KEENABLE_ENGINE, *names)
        return names

    async def _inventory(self, *, fresh: bool) -> ConfigPayload:
        async with self._config_lock:
            if fresh or self._config is None or self._clock() - self._config_at >= 600:
                async with self._query_slots:
                    response = await self._http.get("/config")
                response.raise_for_status()
                self._config = ConfigPayload.model_validate(response.json())
                self._config_at = self._clock()
            return self._config

    async def requested(self, options: SearchOptions, disabled: tuple[str, ...]) -> tuple[str, ...]:
        explicit = tuple(
            dict.fromkeys(e.strip() for e in (options.engines or "").split(",") if e.strip())
        )
        if options.engines and not disabled:
            return explicit
        config = await self._inventory(fresh=bool(disabled))
        config.verify_exclusions(disabled)
        if options.engines:
            installed = {e.name for e in config.engines}
            if self.keenable_on():
                installed.add(KEENABLE_ENGINE)
            return tuple(e for e in explicit if e in installed)
        return config.enabled(options.categories)

    async def cannot_filter_by_date(self, engines: tuple[str, ...]) -> tuple[str, ...]:
        """The named engines SearXNG reports as unable to filter by date (none if unknown)."""
        try:
            config = await self._inventory(fresh=False)
        except (httpx.HTTPError, ValidationError, ValueError):
            return ()
        unable = {e.name for e in config.engines if not e.time_range_support}
        return tuple(e for e in engines if e in unable)

    def takes_both(self, engines: tuple[str, ...]) -> bool:
        """May two forms of one search go to these engines at once?

        Not while another query is running or waiting, so a second form takes no turn from it;
        and not if one of them last failed, so a refusal is heard before it is asked again.
        """
        asked, _ = self._resting.split(engines)
        return not self._asking and self._willing.issuperset(asked)

    async def ask(  # noqa: PLR0913 - the forms of one search share its slots and pacing
        self,
        query: str,
        options: SearchOptions,
        engines: tuple[str, ...],
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None = None,
        *,
        deadline: float | None = None,
        engine_time: EngineTime | None = None,
        unfiltered: frozenset[str] = frozenset(),
        site_scoped: bool = False,
        site: SiteFilter | None = None,
    ) -> tuple[EngineOutcome, ...]:
        """One search is one paced query: a slot and a start, then every engine at once.

        An engine still silent `straggler_wait_s` after the start is given up once most of
        the engines have answered with a row that can be used (`forms.usable_rows`: credited
        to that engine and, under `site`, on the host); its request is ended and it is reported
        as late. With fewer usable answers the search goes on waiting, one answer at a time.
        A site-scoped search keeps the ordinary wait: the engine that lists the host may be
        the slow one, even when the form asked carries no search syntax. `site_scoped` is the
        search that names the host as a plain word: it has no early cutoff of either kind.

        `deadline` (the loop's clock) ends the call's queueing and everything after it. A form
        still queued at it never began: every engine is returned as not started. `engine_time`
        is charged from the moment the form has its slot and start; with a `deadline`, the form
        also ends once the time the search has left is used up, and what has not answered by
        then is reported as late.
        """
        requested = engines
        if options.engines is None:
            # An engine the caller named is asked whatever it answered before.
            engines, _ = self._resting.split(engines)
        queries = engine_queries(query, engines)
        # Slots and start spacing are shared by all callers of the daemon-owned client.
        tasks: list[asyncio.Task[EngineOutcome]] = []
        loop = asyncio.get_running_loop()
        admitted: float | None = None
        self._asking += 1
        try:
            async with asyncio.timeout_at(deadline) as limit, self._query_slots:
                await self._pace()
                admitted = loop.time()
                if deadline is not None and engine_time is not None:
                    limit.reschedule(min(deadline, admitted + engine_time.left_s))
                tasks = [
                    asyncio.create_task(
                        self._ask_engine(
                            queries[engine],
                            engine_language(query, options, engine),
                            options,
                            engine,
                            disabled,
                            windowed=engine not in unfiltered,
                        )
                    )
                    for engine in engines
                ]
                if on_answer is not None:
                    for task in tasks:
                        task.add_done_callback(lambda _: on_answer(_answered(tasks)))
                prioritize = (
                    frozenset(engines) in _FAST_MIXES
                    and options.site is None
                    and not site_scoped
                    and options.engines is None
                    and not options.deep
                    and not has_search_syntax(query)
                )
                try:
                    wait_s = await self._enough(
                        tasks,
                        prioritize,
                        patient=site_scoped,
                        counts=lambda task: _usable(task, site),
                    )
                finally:
                    late = [task for task in tasks if not task.done()]
                    for task in late:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except TimeoutError:
            if admitted is None or not tasks:
                return not_started(requested, QUEUE_LIMIT)
            wait_s = loop.time() - admitted
        finally:
            self._asking -= 1
            if engine_time is not None and admitted is not None:
                engine_time.used_s += loop.time() - admitted
        outcomes = tuple(
            late_outcome(engine, wait_s) if task.cancelled() else task.result()
            for engine, task in zip(engines, tasks, strict=True)
        )
        self.heard(outcomes)
        narrowed = bool(options.site or options.time_range or site_scoped)
        # Keenable counts its own failures (keenable.py).
        theirs = tuple(o for o in outcomes if o.engine != KEENABLE_ENGINE)
        self._resting.heard(queries, theirs, narrowed=narrowed)
        answers = {o.engine: o for o in outcomes}
        return tuple(answers.get(engine) or rested(engine) for engine in requested)

    def heard(self, outcomes: tuple[EngineOutcome, ...]) -> None:
        """Note who `takes_both` may ask: an answer adds an engine and a failure removes it."""
        failed = {o.engine for o in outcomes if o.error}
        self._willing = (self._willing - failed) | {o.engine for o in outcomes if o.answered}

    async def _pace(self) -> None:
        """A full bucket holds two starts and earns one per interval."""
        async with self._query_lock:
            now = self._clock()
            if self._next_start is None:
                self._next_start = now  # The first start leaves one available.
                return
            delay = self._next_start - now
            if delay > 0:
                await asyncio.sleep(delay)
            # Advance the refill schedule once per admitted search. After a long idle
            # period, keep at most one more start available immediately.
            self._next_start = max(self._clock(), self._next_start + self.settings.min_interval_s)

    async def _enough(
        self,
        tasks: list[asyncio.Task[EngineOutcome]],
        prioritize: bool,
        *,
        patient: bool,
        counts: Callable[[asyncio.Task[EngineOutcome]], bool],
    ) -> float:
        """Give a qualified set of early answers a grace, within the ordinary wait.

        Only an answer `counts` toward the majority and the early cutoffs. A `patient` form
        waits for every engine: its caller's deadline is the only limit.
        """
        loop = asyncio.get_running_loop()
        began = loop.time()
        if patient:
            await asyncio.wait(tasks)
            return loop.time() - began
        reading = pages_in_hand.get() if prioritize else None
        in_hand = asyncio.ensure_future(reading.wait()) if reading is not None else None
        try:
            return await self._enough_or_read(tasks, prioritize, counts, began, in_hand)
        finally:
            if in_hand is not None:
                in_hand.cancel()

    async def _enough_or_read(
        self,
        tasks: list[asyncio.Task[EngineOutcome]],
        prioritize: bool,
        counts: Callable[[asyncio.Task[EngineOutcome]], bool],
        began: float,
        in_hand: asyncio.Future[Any] | None,
    ) -> float:
        loop = asyncio.get_running_loop()
        ordinary = began + self.settings.straggler_wait_s
        most = len(tasks) // 2 + 1
        cutoff = ordinary
        done: set[asyncio.Task[EngineOutcome]] = set()
        pending = set(tasks)
        while pending:
            now = loop.time()
            if prioritize and now < cutoff:
                cutoff = self._early_cutoff(done, counts, began, now, cutoff)
            read = in_hand is not None and in_hand.done() and sum(map(counts, done)) >= 3
            if (now >= cutoff or read) and sum(map(counts, done)) >= most:
                return now - began
            waiting: set[asyncio.Future[Any]] = {*pending}
            if in_hand is not None and not in_hand.done():
                waiting.add(in_hand)
            answered, _ = await asyncio.wait(
                waiting,
                timeout=(cutoff - now) if now < cutoff else None,
                return_when=asyncio.FIRST_COMPLETED,
            )
            finished = {task for task in pending if task in answered}
            pending -= finished
            done |= finished
        return self.settings.straggler_wait_s

    @staticmethod
    def _early_cutoff(
        done: set[asyncio.Task[EngineOutcome]],
        counts: Callable[[asyncio.Task[EngineOutcome]], bool],
        began: float,
        now: float,
        cutoff: float,
    ) -> float:
        names = {
            outcome.engine
            for task in done
            if counts(task)
            and (outcome := task.result()).payload is not None
            and outcome.engine not in dict(outcome.payload.unresponsive_engines)
        }
        if len(names) >= 4 and names >= _FAST_CORE:
            return min(cutoff, now + _FAST_FOUR_GRACE_S)
        if names >= _FAST_MAJORITY:
            return min(cutoff, max(began + _FAST_MAJORITY_MIN_S, now + _FAST_MAJORITY_GRACE_S))
        return cutoff

    async def _ask_engine(
        self,
        query: str,
        language: str | None,
        options: SearchOptions,
        engine: str,
        disabled: tuple[str, ...],
        *,
        windowed: bool = True,
    ) -> EngineOutcome:
        params = {"format": "json", "q": query, "pageno": "1", "engines": engine}
        # No categories: SearXNG adds every engine of a named category to an engines= list.
        # An engine that cannot filter by date is asked without the window (SearXNG would
        # skip it and answer nothing); the page-date check applies to what it returns.
        optional = {"language": language, "time_range": options.time_range if windowed else None}
        params.update({name: value for name, value in optional.items() if value is not None})
        # A search may have waited behind other searches since it checked the inventory.
        if await self.current_disabled() != disabled:
            raise EngineChoiceMismatch(
                "Engine choices changed while this search was running. Retry the search."
            )
        if engine == KEENABLE_ENGINE and self.keenable_on():
            return await self._keenable.ask(query, options, windowed=windowed)
        try:
            if disabled:
                # Keep the opt-out auditable without logging search terms or result URLs.
                logger.info(
                    {
                        "operation": "diagnostic",
                        "event": "search_engine_request",
                        "engine": _log_engine(engine),
                    }
                )
            response = await self._http.get("/search", params=params)
            response.raise_for_status()
            return EngineOutcome(engine, SearchPayload.model_validate(response.json()))
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            return failure_outcome(engine, exc)


def _answered(tasks: list[asyncio.Task[EngineOutcome]]) -> tuple[EngineList, ...]:
    """The lists of the engines that have answered with results, in requested order."""
    return tuple(
        EngineList(outcome.engine, outcome.payload.results)
        for task in tasks
        if task.done() and _has_results(task) and (outcome := task.result()).payload is not None
    )


def _has_results(task: asyncio.Task[EngineOutcome]) -> bool:
    if task.cancelled() or task.exception() is not None:
        return False
    payload = task.result().payload
    return payload is not None and bool(payload.results)


def _usable(task: asyncio.Task[EngineOutcome], site: SiteFilter | None) -> bool:
    """An answer that can reach the listing, the only kind that counts toward giving up."""
    return not task.cancelled() and task.exception() is None and usable_rows(task.result(), site)


def late_outcome(engine: str, wait_s: float) -> EngineOutcome:
    logger.info(
        {
            "operation": "diagnostic",
            "event": "search_engine_late",
            "engine": _log_engine(engine),
            "wait_s": round(wait_s, 3),
        }
    )
    return EngineOutcome(engine, stopped_after_s=wait_s)


def failure_outcome(engine: str, exc: Exception) -> EngineOutcome:
    logger.warning(
        {
            "operation": "diagnostic",
            "event": "search_backend_failed",
            "engine": _log_engine(engine),
            "reason": type(exc).__name__,
        }
    )
    connection = isinstance(
        exc,
        (
            httpx.NetworkError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.WriteTimeout,
            httpx.RemoteProtocolError,
        ),
    )
    reason = (
        "HTTP 429"
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
        else type(exc).__name__
    )
    return EngineOutcome(engine, reason=reason, connection_failed=connection)


def failed_search(
    query: str, requested: tuple[str, ...], failures: tuple[EngineOutcome, ...]
) -> SearchResponse:
    """Every request failed: the backend, not one engine, is the problem."""
    if all(f.connection_failed for f in failures):
        warning = (
            "Search backend unavailable. For local search, run hearth setup (if search runs in"
            " Docker, start Docker first). For your own SearXNG, start that server."
        )
    else:
        reason = next(f.reason for f in failures if not f.connection_failed)
        warning = (
            f"Search backend returned an invalid or failed response ({reason}); "
            "check the backend response and engine health."
        )
    reasons = {f.engine: f.reason for f in failures}
    return SearchResponse(
        query=query,
        engines=tuple(
            EngineHealth(name=name, ok=False, reason=reasons.get(name, failures[0].reason))
            for name in requested
        ),
        warnings=(warning,),
        # No request was answered, so nothing was searched: an error, not an empty web.
        error=warning,
    )
