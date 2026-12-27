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
from hearth.config import KEENABLE_ENGINE, SearchSettings
from hearth.egress.context import cache_partition, route_partition
from hearth.models import SearchOptions, SearchResponse
from hearth.policy.gate import PolicyGate
from hearth.ports import ScrapeEngine
from hearth.search import comparison
from hearth.search.asking import Asking, host_word_note
from hearth.search.backend import SearxngBackend, failed_search, failure_outcome
from hearth.search.forms import EngineOutcome
from hearth.search.fusion import EngineList
from hearth.search.health import degraded, note_unfiltered
from hearth.search.health import status as search_status
from hearth.search.listing import Listing
from hearth.search.listing_filters import final_filter_notes
from hearth.search.order_so_far import OrderSoFar, order_so_far
from hearth.search.parsing import (
    EngineChoiceMismatch,
    SearchPayload,
    engine_query,
    host_form,
    phrase_warning,
    prefer_phrases,
    routed_options,
    site_filter,
)
from hearth.search.previews import cut_previews
from hearth.search.primary import Lead, keenable_first, leads
from hearth.search.ranker import packaged_model
from hearth.search.result_copies import collapse
from hearth.search.topic import listing_word_warning
from hearth.search.trees import TreeModel

logger = logging.getLogger(__name__)
BATCH_TIMEOUT_S = 110.0
# A search's extra forms stop this long after it began. Past it the batch is about to give up
# on the whole query, so the forms still queued are reported as not run and the listing it has
# is returned (docs/DESIGN.md section 10).
FORMS_LIMIT_S = 100.0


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
        keenable_transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        model: Callable[[], TreeModel | None] = packaged_model,
        augment: AugmentSearch | None = None,
        gate: PolicyGate | None = None,
        backend: SearxngBackend | None = None,
    ) -> None:
        if backend is None:
            backend = SearxngBackend(
                settings or SearchSettings(),
                transport=transport,
                keenable_transport=keenable_transport,
                clock=clock,
                gate=gate,
            )
        elif (
            (transport, keenable_transport) != (None, None)
            or clock is not time.monotonic
            or gate is not None
        ):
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
        on_order: Callable[[OrderSoFar], None] | None = None,
    ) -> SearchResponse:
        """`on_answer` sees the engines' lists so far each time one answers (agreement.py);
        `on_order` the order the search would return if it ended then."""
        options = routed_options(query, options or SearchOptions(), self.settings.cjk_engines)
        try:
            disabled = await self._backend.current_disabled()
            search = self._search(
                query,
                options,
                disabled=disabled,
                fresh=fresh,
                on_answer=on_answer,
                on_order=on_order,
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
        # Cut last: every check above reads the whole preview.
        return await self._listing.attach(cut_previews(response), options, query)

    async def _search(  # noqa: PLR0913 - one search's options and its two listeners
        self,
        query: str,
        options: SearchOptions,
        *,
        fresh: bool,
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        on_order: Callable[[OrderSoFar], None] | None = None,
        comparison_candidates: bool = False,
        single_form: bool = False,
    ) -> SearchResponse:
        cacheable = not fresh and not comparison_candidates and not single_form
        cache_day = datetime.now(UTC).date() if options.time_range else None
        partition = cache_partition() or (route_partition(self._gate) if self._gate else "")
        # The service this client asks: a listing answered by another one is not an answer.
        endpoint = self._backend.service()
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
            query, options, disabled, on_answer, comparison_candidates, on_order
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
        on_order: Callable[[OrderSoFar], None] | None = None,
    ) -> SearchResponse:
        def others(lead: Lead | None) -> Awaitable[SearchResponse]:
            answered = lead.also(on_answer) if lead else on_answer
            return self._searxng_search(
                query, options, disabled, answered, comparison_candidates, on_order, lead
            )

        if not (self._backend.keenable_on() and leads(options)):
            return await others(None)
        return await keenable_first(
            query,
            options,
            backend=self._backend,
            listing=self._listing,
            disabled=disabled,
            comparison_candidates=comparison_candidates,
            on_answer=on_answer,
            on_order=on_order,
            others=others,
        )

    async def _searxng_search(
        self,
        query: str,
        options: SearchOptions,
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        comparison_candidates: bool,
        on_order: Callable[[OrderSoFar], None] | None,
        lead: Lead | None,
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
        ordering: set[asyncio.Task[None]] = set()
        answered = on_answer
        ordered: tuple[str, ...] = ()
        if on_order is not None and not (options.site or options.time_range or options.deep):

            def answered(lists: tuple[EngineList, ...]) -> None:
                nonlocal ordered
                if on_answer is not None:
                    on_answer(lists)
                known, ordered = ordered, tuple(item.engine for item in lists)
                # An engine that failed adds nothing to the order, and once every engine has
                # listed something the search itself orders these same lists next.
                if ordered == known or len(ordered) >= len(requested):
                    return
                task = asyncio.create_task(
                    self._order_so_far(query, options, requested, disabled, lists, on_order)
                )
                ordering.add(task)
                task.add_done_callback(ordering.discard)

        try:
            response = await self._ask_and_fuse(
                query,
                options,
                requested,
                disabled,
                answered,
                comparison_candidates,
                unfiltered,
                lead,
            )
        finally:
            for task in ordering:
                task.cancel()
        if not unfiltered:
            return response
        # Say so in the engine health line, where an engine asked differently belongs.
        return response.model_copy(
            update={"engines": note_unfiltered(response.engines, unfiltered)}
        )

    async def _order_so_far(
        self,
        query: str,
        options: SearchOptions,
        requested: tuple[str, ...],
        disabled: tuple[str, ...],
        lists: tuple[EngineList, ...],
        on_order: Callable[[OrderSoFar], None],
    ) -> None:
        """The order these answers alone give, by the ranker the whole search is ordered by."""
        have = {item.engine: SearchPayload(results=item.results) for item in lists}
        # Keenable's list is among them when it answered before the others were done.
        requested = (*(e for e in have if e not in requested), *requested)
        outcomes = tuple(EngineOutcome(engine, have.get(engine)) for engine in requested)
        sent = engine_query(query, options)
        response = await self._listing.fuse(
            query, sent, options, requested, outcomes, disabled=disabled
        )
        on_order(order_so_far(query, collapse(response.results), lists))

    async def _ask_and_fuse(  # noqa: PLR0913, PLR0917 - the parts of one search
        self,
        query: str,
        options: SearchOptions,
        requested: tuple[str, ...],
        disabled: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        comparison_candidates: bool,
        unfiltered: frozenset[str] = frozenset(),
        lead: Lead | None = None,
    ) -> SearchResponse:
        forms = Asking(
            self._backend,
            options,
            disabled,
            unfiltered,
            site_filter(query, options.site),
            engine_s=self.settings.timeout_s,
            deadline=asyncio.get_running_loop().time() + FORMS_LIMIT_S,
        )
        sent = engine_query(query, options)
        additional: tuple[EngineOutcome, ...] = ()
        if options.site:
            # A site operator can change page-one recall in either direction (R02/R03).
            # Run the other form directly, preserving the original page if time runs out.
            outcomes, additional = await forms.both(sent, query, requested, on_answer)
        else:
            outcomes = await forms.first(sent, requested, on_answer)
        if lead:
            outcomes, requested = await lead.join(outcomes, requested)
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
        if response.results or not forms.site.active:
            return response
        # Engines treat `site:` in their own way (Yahoo ignores it, Yandex can answer nothing,
        # Naver lists one off-topic page), so every row can be off-site. Ask once more with
        # the host as an ordinary word; hearth's own host filter keeps only that host's pages.
        engines = tuple(
            o.engine
            for o in outcomes
            if o.engine != KEENABLE_ENGINE
            and o.may_ask_again
            and all(a.may_ask_again for a in additional if a.engine == o.engine)
        )
        if not engines:
            return response
        hosted = await forms.further(host_form(query, options.site), engines, host_word=True)
        # A retry that failed or never began is part of the answer: engine health names it,
        # and the note says the empty listing is not a finding.
        retried = await fused((*additional, *hosted))
        note = host_word_note(forms.site, hosted, found=bool(retried.results))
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
