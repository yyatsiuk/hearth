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
from hearth.search.health import degraded, note_unfiltered
from hearth.search.health import status as search_status
from hearth.search.listing import Listing
from hearth.search.listing_filters import final_filter_notes
from hearth.search.parsing import (
    EngineChoiceMismatch,
    SiteFilter,
    engine_query,
    host_form,
    phrase_warning,
    prefer_phrases,
    routed_options,
    site_filter,
)
from hearth.search.ranker import packaged_model
from hearth.search.topic import listing_word_warning
from hearth.search.trees import TreeModel

logger = logging.getLogger(__name__)
BATCH_TIMEOUT_S = 110.0


type AugmentSearch = Callable[
    [str, SearchOptions, Awaitable[SearchResponse]], Awaitable[SearchResponse]
]


def _host_word_note(site: SiteFilter, *, found: bool) -> str:
    if not found:
        hosts = " or ".join(site.hosts)
        return (
            f"A second search naming {hosts} as a plain word was also tried; it listed no "
            "matching page of the host either."
        )
    targets = " or ".join(f"site:{host}" for host in site.hosts)
    return (
        f"{targets} returned no matching page from any engine; these pages come from a second "
        "search that names the host as a plain word and keeps only that host."
    )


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
        # Cached replies and publisher records can reach this point without the listing ranker.
        ordered = prefer_phrases(query, response.results)
        if ordered is not response.results:
            response = response.model_copy(update={"results": ordered})
        response = final_filter_notes(response.for_limit(options.max_results), options)
        if warning := listing_word_warning(query, response.results):
            response = response.model_copy(update={"warnings": (*response.warnings, warning)})
        if response.topic_notes and degraded(response):
            response = response.model_copy(
                update={"warnings": (*response.topic_notes, *response.warnings)}
            )
        if warning := phrase_warning(query, response.results):
            response = response.model_copy(update={"warnings": (*response.warnings, warning)})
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
        # The service this client asks: a listing answered by another one is not an answer.
        endpoint = self._backend.settings.searxng_url
        if self._cache and cacheable:
            cached = await self._cache.get_search(
                query, options, disabled=disabled, partition=partition, endpoint=endpoint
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
                        endpoint=endpoint,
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
                endpoint=endpoint,
            )
        return response

    async def _engine_search(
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
        unfiltered = frozenset(
            await self._backend.cannot_filter_by_date(requested)
            if options.time_range and requested
            else ()
        )
        if not requested:
            if disabled:
                detail = (
                    "No eligible search engines for this request after applying disabled_engines."
                )
                return SearchResponse(query=query, error=detail, warnings=(detail,))
            return SearchResponse(
                query=query, warnings=("Engine inventory is empty; search health is unknown.",)
            )
        response = await self._ask_and_fuse(
            query, options, requested, disabled, on_answer, comparison_candidates, unfiltered
        )
        if not unfiltered:
            return response
        # Say so in the engine health line, where an engine asked differently belongs.
        return response.model_copy(
            update={"engines": note_unfiltered(response.engines, unfiltered)}
        )

    async def _ask_and_fuse(
        self,
        query: str,
        options: SearchOptions,
        requested: tuple[str, ...],
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        comparison_candidates: bool,
        unfiltered: frozenset[str] = frozenset(),
    ) -> SearchResponse:
        deadline = asyncio.get_running_loop().time() + self.settings.timeout_s
        sent = engine_query(query, options)
        outcomes = await self._backend.ask(
            sent, options, requested, disabled, on_answer, unfiltered=unfiltered
        )
        additional: tuple[EngineOutcome, ...] = ()
        if options.site:
            # A site operator can change page-one recall in either direction (R02/R03).
            # Run the other form directly, preserving the original page if time runs out.
            engines = tuple(o.engine for o in outcomes if o.may_ask_again)
            if engines and asyncio.get_running_loop().time() < deadline:
                additional = await self._backend.ask(
                    query, options, engines, disabled, deadline=deadline, unfiltered=unfiltered
                )
        if all(o.payload is None for o in (*outcomes, *additional)):
            return failed_search(query, requested, outcomes)

        async def fused(more: tuple[EngineOutcome, ...]) -> SearchResponse:
            return await self._listing.fuse(
                query,
                sent,
                options,
                requested,
                outcomes,
                comparison_candidates=comparison_candidates,
                additional=more,
                disabled=disabled,
            )

        response = await fused(additional)
        site = site_filter(query, options.site)
        if response.results or not site.active:
            return response
        # Engines treat `site:` in their own way (Yahoo ignores it, Yandex can answer nothing,
        # Naver lists one off-topic page), so every row can be off-site. Ask once more with
        # the host as an ordinary word; hearth's own host filter keeps only that host's pages.
        engines = tuple(
            o.engine
            for o in outcomes
            if o.may_ask_again and all(a.may_ask_again for a in additional if a.engine == o.engine)
        )
        if not engines or asyncio.get_running_loop().time() >= deadline:
            return response
        hosted = await self._backend.ask(
            host_form(query, options.site),
            options,
            engines,
            disabled,
            deadline=deadline,
            unfiltered=unfiltered,
            site_scoped=True,
        )
        if all(o.payload is None for o in hosted):
            return response
        retried = await fused((*additional, *hosted))
        note = _host_word_note(site, found=bool(retried.results))
        return retried.model_copy(update={"warnings": (note, *retried.warnings)})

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
                else self._batch_error(query, "Batch search timed out.", options)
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
            return self._batch_error(query, detail, options)

    def _batch_error(self, query: str, error: str, options: SearchOptions | None) -> SearchResponse:
        note = phrase_warning(query, ())
        return SearchResponse(
            query=query,
            error=error,
            disabled_engines=self._backend.disabled(),
            warnings=(error, note) if note else (error,),
        ).for_limit((options or SearchOptions()).max_results)
