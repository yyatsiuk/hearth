"""Keenable first: its list alone when it serves, the other engines when it does not."""

import asyncio
from collections.abc import Awaitable, Callable

from hearth.config import KEENABLE_ENGINE
from hearth.models import EngineHealth, SearchOptions, SearchResponse
from hearth.search.backend import SearxngBackend, late_outcome
from hearth.search.forms import EngineOutcome
from hearth.search.fusion import EngineList, fuse
from hearth.search.listing import Listing
from hearth.search.order_so_far import OrderSoFar, order_so_far
from hearth.search.parsing import engine_query, site_filter
from hearth.search.topic import content_terms, topic_share

HEDGE_S = 1.2  # with no answer by then the others are asked too
_MIN_USABLE = 3
_MIN_TOPIC_SHARE = 0.5
_LATE = f"Keenable had not answered after {HEDGE_S} s"

type OnAnswer = Callable[[tuple[EngineList, ...]], None]


def leads(options: SearchOptions) -> bool:
    """A normal search: no engine named and no category but the general one."""
    return options.engines is None and (options.categories or "general") == "general"


def shortfall(query: str, options: SearchOptions, outcome: EngineOutcome) -> str:
    """Why this answer cannot stand alone; nothing when it can."""
    if outcome.payload is None:
        reason = (outcome.error or "no answer").removeprefix("suspended: ")
        return f"Keenable did not answer: {reason}"
    rows = outcome.payload.results
    lists = [EngineList(KEENABLE_ENGINE, rows)]
    if len(fuse(lists, site=site_filter(query, options.site))) < _MIN_USABLE:
        return f"Keenable returned fewer than {_MIN_USABLE} usable results"
    terms = content_terms(query)
    if all(topic_share(terms, r.title, r.content, r.url) < _MIN_TOPIC_SHARE for r in rows):
        return "No Keenable result holds half of the question's topic words"
    return ""


def _rows(outcome: EngineOutcome) -> tuple[EngineList, ...]:
    if outcome.payload is None or not outcome.payload.results:
        return ()
    return (EngineList(KEENABLE_ENGINE, outcome.payload.results),)


class Lead:
    """Keenable's request while, or after, the other engines are asked."""

    def __init__(
        self, task: asyncio.Task[EngineOutcome], why: str, began: float, patience_s: float
    ) -> None:
        self.task, self.why = task, why
        self._until = began + patience_s
        self.heard: EngineOutcome | None = None

    def also(self, on_answer: OnAnswer | None) -> OnAnswer | None:
        """The listener the other engines report to, told Keenable's list as well."""
        if on_answer is None:
            return None

        def answered(lists: tuple[EngineList, ...]) -> None:
            done = self.task.done() and not self.task.cancelled()
            on_answer((*(_rows(self.task.result()) if done else ()), *lists))

        return answered

    async def outcome(self, *, others_found: bool) -> EngineOutcome:
        """With rows from the others, a silent Keenable is a straggler like any engine."""
        if self.heard is None:
            loop = asyncio.get_running_loop()
            if others_found and not self.task.done():
                await asyncio.wait({self.task}, timeout=max(0.0, self._until - loop.time()))
                if not self.task.done():
                    self.task.cancel()
                    self.heard = late_outcome(KEENABLE_ENGINE, HEDGE_S)
                    return self.heard
            self.heard = await self.task
        return self.heard

    async def join(
        self, outcomes: tuple[EngineOutcome, ...], requested: tuple[str, ...]
    ) -> tuple[tuple[EngineOutcome, ...], tuple[str, ...]]:
        """Put Keenable's list first among the others', if it gave one."""
        found = any(o.payload and o.payload.results for o in outcomes)
        mine = await self.outcome(others_found=found)
        if not _rows(mine):
            return outcomes, requested
        return (mine, *outcomes), (KEENABLE_ENGINE, *requested)


def _health(outcome: EngineOutcome) -> EngineHealth:
    slow = outcome.stopped_after_s is not None
    reason = "slow; stopped waiting" if slow else outcome.error
    if not slow and outcome.answered and not _rows(outcome):
        reason = "no results"
    return EngineHealth(name=KEENABLE_ENGINE, ok=not outcome.error, reason=reason)


async def keenable_first(  # noqa: PLR0913 - the parts of one search that both paths need
    query: str,
    options: SearchOptions,
    *,
    backend: SearxngBackend,
    listing: Listing,
    disabled: tuple[str, ...],
    comparison_candidates: bool,
    on_answer: OnAnswer | None,
    on_order: Callable[[OrderSoFar], None] | None,
    others: Callable[[Lead], Awaitable[SearchResponse]],
) -> SearchResponse:
    async def alone(outcome: EngineOutcome) -> SearchResponse:
        return await listing.fuse(
            query,
            engine_query(query, options),
            options,
            (KEENABLE_ENGINE,),
            (outcome,),
            comparison_candidates=comparison_candidates,
            disabled=disabled,
        )

    task = backend.start_keenable(query, options)
    began = asyncio.get_running_loop().time()
    try:
        await asyncio.wait({task}, timeout=HEDGE_S)
        why = shortfall(query, options, task.result()) if task.done() else _LATE
        if task.done() and (lists := _rows(task.result())) and on_answer:
            on_answer(lists)
        if not why:
            response = await alone(task.result())
            if on_order and not (options.site or options.time_range or options.deep):
                on_order(order_so_far(query, response.results, lists))
            return response
        lead = Lead(task, why, began, backend.settings.straggler_wait_s)
        response = await others(lead)
        mine = await lead.outcome(others_found=bool(response.results))
    finally:
        task.cancel()
    return await _with_keenable(response, mine, why, alone)


async def _with_keenable(
    response: SearchResponse,
    mine: EngineOutcome,
    why: str,
    alone: Callable[[EngineOutcome], Awaitable[SearchResponse]],
) -> SearchResponse:
    """Name Keenable and say why the others were asked. A warning also keeps it uncached."""
    note = f"{why}; the other engines were asked."
    if response.failed and _rows(mine):
        # The others could not be asked at all: what Keenable gave is the answer.
        kept = await alone(mine)
        note = f"{why}; the other engines could not be asked."
        return kept.model_copy(
            update={
                "engines": (*kept.engines, *response.engines),
                "warnings": (note, *kept.warnings),
            }
        )
    engines = response.engines
    if all(e.name != KEENABLE_ENGINE for e in engines):
        engines = (_health(mine), *engines)
    update: dict[str, object] = {"engines": engines, "warnings": (note, *response.warnings)}
    return response.model_copy(update=update)
