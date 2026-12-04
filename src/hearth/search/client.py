"""The search client: cache lookup, the daemon's augment hook, batch search and the public
methods. SearXNG I/O is `backend.py`; ordering, comparison and page reads are `listing.py`."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx
from pydantic import ValidationError

from hearth.cache.store import SQLiteCache
from hearth.config import SearchSettings
from hearth.egress.context import cache_partition, route_partition
from hearth.models import SearchOptions, SearchResponse
from hearth.policy.gate import PolicyGate
from hearth.ports import ScrapeEngine
from hearth.search import comparison
from hearth.search.backend import SearxngBackend, failed_search, failure_outcome
from hearth.search.forms import EngineOutcome
from hearth.search.fusion import EngineList
from hearth.search.health import degraded, left_out_for_date
from hearth.search.health import status as search_status
from hearth.search.listing import Listing
from hearth.search.listing_filters import final_filter_notes
from hearth.search.parsing import EngineChoiceMismatch, engine_query, routed_options
from hearth.search.ranker import packaged_model
from hearth.search.topic import listing_word_warning
from hearth.search.trees import TreeModel

logger = logging.getLogger(__name__)
BATCH_TIMEOUT_S = 110.0


type AugmentSearch = Callable[
    [str, SearchOptions, Awaitable[SearchResponse]], Awaitable[SearchResponse]
]


class SearxngClient:
    def __init__(  # noqa: PLR0913 - injectable I/O, ranking and the daemon's live opt-out
        self,
        settings: SearchSettings | None = None,
        *,
        engine: ScrapeEngine | None = None,
        cache: SQLiteCache | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        model: Callable[[], TreeModel | None] = packaged_model,
        augment: AugmentSearch | None = None,
        gate: PolicyGate | None = None,
        backend: SearxngBackend | None = None,
    ) -> None:
        if backend is None:
            backend = SearxngBackend(
                settings or SearchSettings(), transport=transport, clock=clock, gate=gate
            )
        elif transport is not None or clock is not time.monotonic or gate is not None:
            raise ValueError("Pass transport, clock and gate to the supplied backend.")
        self._backend = backend
        self.settings = settings or backend.settings
        self._listing = Listing(self.settings, engine=engine, model=model)
        self._cache = cache
        self._gate = backend.gate
        self._augment = augment

    async def close(self) -> None:
        await self._backend.close()

    async def enabled_engines(
        self, categories: str | None = None, *, fresh: bool = False
    ) -> tuple[str, ...]:
        return await self._backend.enabled(categories, fresh=fresh)

    async def search(
        self,
        query: str,
        options: SearchOptions | None = None,
        *,
        fresh: bool = False,
        single_form: bool = False,
        on_answer: Callable[[tuple[EngineList, ...]], None] | None = None,
    ) -> SearchResponse:
        """`on_answer` sees the engines' lists so far each time one answers (agreement.py)."""
        options = routed_options(query, options or SearchOptions(), self.settings.cjk_engines)
        try:
            disabled = await self._backend.current_disabled()
            search = self._search(
                query,
                options,
                disabled=disabled,
                fresh=fresh,
                on_answer=on_answer,
                single_form=single_form,
            )
            response = (
                await self._augment(query, options, search) if self._augment else await search
            )
        except EngineChoiceMismatch as exc:
            disabled = self._backend.disabled()
            response = SearchResponse(query=query, error=str(exc), warnings=(str(exc),))
        if disabled:
            response = response.model_copy(update={"disabled_engines": disabled})
        response = final_filter_notes(response.for_limit(options.max_results), options)
        if warning := listing_word_warning(query, response.results):
            response = response.model_copy(update={"warnings": (*response.warnings, warning)})
        if response.topic_notes and degraded(response):
            response = response.model_copy(
                update={"warnings": (*response.topic_notes, *response.warnings)}
            )
        return await self._listing.attach(response, options, query)

    async def _search(
        self,
        query: str,
        options: SearchOptions,
        *,
        fresh: bool,
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        comparison_candidates: bool = False,
        single_form: bool = False,
    ) -> SearchResponse:
        cacheable = not fresh and not comparison_candidates and not single_form
        cache_day = datetime.now(UTC).date() if options.time_range else None
        partition = cache_partition() or (route_partition(self._gate) if self._gate else "")
        if self._cache and cacheable:
            cached = await self._cache.get_search(
                query, options, disabled=disabled, partition=partition
            )
            if cached is not None:
                return cached
        if not single_form and (row_queries := comparison.comparison_queries(query)):
            listings = options.model_copy(update={"deep": False, "scrape_top": 0})
            # Started together: the shared slots and start pacing still space them for the
            # engines, and the caller no longer waits for each row to end before the next.
            reports = list(
                await asyncio.gather(
                    *(
                        self._search(
                            row_query,
                            routed_options(row_query, listings, self.settings.cjk_engines),
                            fresh=fresh,
                            disabled=disabled,
                            on_answer=None,
                            comparison_candidates=options.time_range is not None,
                        )
                        for row_query in row_queries
                    )
                )
            )
            if any(r.results for r in reports):
                response = await self._listing.comparison(query, options, reports)
                if self._cache and cacheable:
                    await self._cache.put_search(
                        query,
                        options,
                        response,
                        status_of=search_status,
                        day=cache_day,
                        disabled=disabled,
                        partition=partition,
                    )
                return response
            # All row searches were empty; the original wording still gets a chance.
        response = await self._engine_search(
            query, options, disabled, on_answer, comparison_candidates
        )
        if self._cache and cacheable:
            await self._cache.put_search(
                query,
                options,
                response,
                status_of=search_status,
                day=cache_day,
                disabled=disabled,
                partition=partition,
            )
        return response

    async def _engine_search(  # noqa: PLR0911 - one early reply per way no engine can be asked
        self,
        query: str,
        options: SearchOptions,
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        comparison_candidates: bool,
    ) -> SearchResponse:
        try:
            requested = await self._backend.requested(options, disabled)
        except EngineChoiceMismatch as exc:
            return SearchResponse(query=query, error=str(exc), warnings=(str(exc),))
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            return failed_search(query, (), (failure_outcome("", exc),))
        left_out = (
            await self._backend.cannot_filter_by_date(requested)
            if options.time_range and requested
            else ()
        )
        if left_out and len(left_out) == len(requested):
            detail = (
                f"{', '.join(left_out)} cannot filter by date; no search was sent "
                "because this one has a time window."
            )
            return SearchResponse(query=query, error=detail, warnings=(detail,))
        if not requested:
            if disabled:
                detail = (
                    "No eligible search engines for this request after applying disabled_engines."
                )
                return SearchResponse(query=query, error=detail, warnings=(detail,))
            return SearchResponse(
                query=query, warnings=("Engine inventory is empty; search health is unknown.",)
            )
        searched = tuple(e for e in requested if e not in left_out)
        response = await self._ask_and_fuse(
            query, options, searched, disabled, on_answer, comparison_candidates
        )
        if not left_out:
            return response
        # Say so in the engine health line, where an engine that was not asked belongs.
        health = (*response.engines, *(left_out_for_date(name) for name in left_out))
        order = {name: i for i, name in enumerate(requested)}
        return response.model_copy(
            update={"engines": tuple(sorted(health, key=lambda e: order.get(e.name, len(order))))}
        )

    async def _ask_and_fuse(
        self,
        query: str,
        options: SearchOptions,
        requested: tuple[str, ...],
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        comparison_candidates: bool,
    ) -> SearchResponse:
        deadline = asyncio.get_running_loop().time() + self.settings.timeout_s
        sent = engine_query(query, options)
        outcomes = await self._backend.ask(sent, options, requested, disabled, on_answer)
        additional: tuple[EngineOutcome, ...] = ()
        if options.site:
            # A site operator can change page-one recall in either direction (R02/R03).
            # Run the other form directly, preserving the original page if time runs out.
            engines = tuple(o.engine for o in outcomes if o.may_ask_again)
            if engines and asyncio.get_running_loop().time() < deadline:
                additional = await self._backend.ask(
                    query, options, engines, disabled, deadline=deadline
                )
        if all(o.payload is None for o in (*outcomes, *additional)):
            return failed_search(query, requested, outcomes)
        return await self._listing.fuse(
            query,
            sent,
            options,
            requested,
            outcomes,
            comparison_candidates=comparison_candidates,
            additional=additional,
            disabled=disabled,
        )

    async def batch_search(
        self, queries: tuple[str, ...], options: SearchOptions | None = None
    ) -> tuple[SearchResponse, ...]:
        tasks = [
            asyncio.create_task(self._batch_item(index, query, options))
            for index, query in enumerate(queries)
        ]
        try:
            done, pending = await asyncio.wait(tasks, timeout=BATCH_TIMEOUT_S)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            return tuple(
                task.result()
                if task in done
                else SearchResponse(
                    query=query,
                    error="Batch search timed out.",
                    disabled_engines=self._backend.disabled(),
                    warnings=("Batch search timed out.",),
                ).for_limit((options or SearchOptions()).max_results)
                for query, task in zip(queries, tasks, strict=True)
            )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _batch_item(
        self, index: int, query: str, options: SearchOptions | None
    ) -> SearchResponse:
        try:
            return await self.search(query, options)
        except Exception as exc:
            # Keep query text and exception details out of daemon logs.
            logger.error(
                {
                    "operation": "search",
                    "event": "batch_item_failed",
                    "index": index,
                    "reason": type(exc).__name__,
                }
            )
            detail = f"Search query failed ({type(exc).__name__}); check daemon logs."
            return SearchResponse(
                query=query,
                error=detail,
                disabled_engines=self._backend.disabled(),
                warnings=(detail,),
            ).for_limit((options or SearchOptions()).max_results)
