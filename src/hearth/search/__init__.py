"""SearXNG search: per-engine lists fused and ranked here, honest health reporting, and
optional page reads through the engine (to order a deep search, or to return pages)."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime

import httpx
from pydantic import ValidationError

from hearth.cache import SQLiteCache
from hearth.config import SearchSettings
from hearth.daemon.http import BoundedTransport
from hearth.models import (
    Document,
    EngineHealth,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
    TimeRange,
)
from hearth.ports import ScrapeEngine
from hearth.read_focus import TABLE_RESULT_LIMIT, focused, table_url
from hearth.search import comparison
from hearth.search.deep import annotate, page_evidence, read_pages
from hearth.search.forms import EngineOutcome as EngineOutcome
from hearth.search.forms import engine_lists, follow_up_notice, form_health, topicality
from hearth.search.fusion import EngineList, FusedResult, fuse
from hearth.search.listing_filters import final_filter_notes, restrict_time, site_listings
from hearth.search.parsing import (
    ConfigPayload,
    SearchPayload,
    SiteFilter,
    engine_language,
    engine_queries,
    engine_query,
    has_search_syntax,
    routed_options,
    site_content_words,
    site_filter,
)
from hearth.search.ranker import model_applies, packaged_model, rank
from hearth.search.same_page import merge_same_pages
from hearth.search.subject import SubjectSite, resolve_site
from hearth.search.topic import identifier_miss, keep_on_topic
from hearth.search.trees import TreeModel

logger = logging.getLogger(__name__)
BATCH_TIMEOUT_S = 110.0
# DuckDuckGo Web and Yandex supplied the most unique top-five results in the
# recorded known-item and research searches. Keep this limited to that engine mix.
_FAST_ENGINES = frozenset({"duckduckgo web", "yandex", "yahoo", "naver"})
# A SearXNG not restarted since swisscows left the list still enables it; it never answers
# (searxng/settings.yml), so that mix waits as the four do.
_FAST_MIXES = frozenset({_FAST_ENGINES, _FAST_ENGINES | {"swisscows"}})
_FAST_CORE = frozenset({"duckduckgo web", "yandex"})
_FAST_MAJORITY = _FAST_CORE | {"yahoo"}
_FAST_MAJORITY_MIN_S = 1.35
_FAST_MAJORITY_GRACE_S = 0.30
_FAST_FOUR_GRACE_S = 0.20


type AugmentSearch = Callable[
    [str, SearchOptions, Awaitable[SearchResponse]], Awaitable[SearchResponse]
]


class SearxngClient:
    def __init__(
        self,
        settings: SearchSettings | None = None,
        *,
        engine: ScrapeEngine | None = None,
        cache: SQLiteCache | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        model: Callable[[], TreeModel | None] = packaged_model,
        augment: AugmentSearch | None = None,
    ) -> None:
        self.settings = settings or SearchSettings()
        self._engine, self._cache, self._clock = engine, cache, clock
        self._model = model
        self._augment = augment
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
        # Two deep searches read at a time, so a batch does not queue a hundred pages at
        # once and lose them all to the deadline.
        self._deep_slots = asyncio.Semaphore(2)
        self._next_start: float | None = None

    async def close(self) -> None:
        await self._http.aclose()

    async def enabled_engines(
        self, categories: str | None = None, *, fresh: bool = False
    ) -> tuple[str, ...]:
        async with self._config_lock:
            if fresh or self._config is None or self._clock() - self._config_at >= 600:
                async with self._query_slots:
                    response = await self._http.get("/config")
                response.raise_for_status()
                self._config = ConfigPayload.model_validate(response.json())
                self._config_at = self._clock()
        selected = set((categories or "general").split(","))
        return tuple(
            e.name
            for e in self._config.engines
            if e.enabled and not e.disabled and selected.intersection(e.categories)
        )

    async def search(
        self,
        query: str,
        options: SearchOptions | None = None,
        *,
        fresh: bool = False,
        on_answer: Callable[[tuple[EngineList, ...]], None] | None = None,
    ) -> SearchResponse:
        """`on_answer` sees the engines' lists so far each time one answers (agreement.py)."""
        options = routed_options(query, options or SearchOptions(), self.settings.cjk_engines)
        search = self._search(query, options, fresh=fresh, on_answer=on_answer)
        response = await self._augment(query, options, search) if self._augment else await search
        response = final_filter_notes(response.for_limit(options.max_results), options)
        if identifier_miss(query, response.results):
            warning = (
                "None of the query's keywords appears as a whole word in the returned titles, "
                "snippets or URLs. A linked page may still contain a match."
            )
            response = response.model_copy(update={"warnings": (*response.warnings, warning)})
        if response.topic_notes and response.degraded:
            response = response.model_copy(
                update={"warnings": (*response.topic_notes, *response.warnings)}
            )
        if not options.scrape_top or self._engine is None:
            return response
        # A primary listing can have entered the requested top pages after the engine search.
        results, _ = await self._scrape_top(
            response.results, options.scrape_top, table_query=query, fallback=options.fallback
        )
        return response.model_copy(update={"results": results})

    async def _search(
        self,
        query: str,
        options: SearchOptions,
        *,
        fresh: bool,
        on_answer: Callable[[tuple[EngineList, ...]], None] | None,
        comparison_candidates: bool = False,
        comparison_row: bool = False,
    ) -> SearchResponse:
        sent = engine_query(query, options)
        cacheable = not fresh and not comparison_candidates
        cache_day = datetime.now(UTC).date() if options.time_range else None
        if self._cache and cacheable:
            cached = await self._cache.get_search(query, options)
            # Older deep listings used a whole-file refusal to rank and annotate tables.
            if cached is not None and not (
                options.deep
                and options.scrape_top
                and any(r.page and table_url(r.url) for r in cached.results)
            ):
                return await self._refresh_cached_pages(
                    cached, options.scrape_top, fallback=options.fallback
                )
        if row_queries := comparison.comparison_queries(query):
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
                            on_answer=None,
                            comparison_candidates=options.time_range is not None,
                            comparison_row=True,
                        )
                        for row_query in row_queries
                    )
                )
            )
            if any(r.results for r in reports):
                response = await self._comparison(query, options, reports)
                if self._cache and cacheable:
                    await self._cache.put_search(query, options, response, day=cache_day)
                return response
            # All row searches were empty; the original wording still gets a chance.
        requested: tuple[str, ...] = ()
        try:
            if options.engines:
                requested = tuple(
                    dict.fromkeys(e.strip() for e in options.engines.split(",") if e.strip())
                )
            else:
                requested = await self.enabled_engines(options.categories)
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            return _failed_search(query, requested, (_failure("", exc),))
        if not requested:
            return SearchResponse(
                query=query, warnings=("Engine inventory is empty; search health is unknown.",)
            )
        deadline = asyncio.get_running_loop().time() + self.settings.timeout_s
        outcomes = await self._ask_engines(sent, options, requested, on_answer)
        additional: tuple[EngineOutcome, ...] = ()
        follow_site = None
        scoped = site_filter(query, options.site)
        subject = SubjectSite() if scoped.active else resolve_site(query, engine_lists(outcomes))
        if subject.missing and not comparison_row:
            follow_site = subject.host
        if options.site or follow_site:
            # A site operator can change page-one recall in either direction (R02/R03).
            # Run the other form directly, preserving the original page if time runs out.
            engines = tuple(o.engine for o in outcomes if o.may_ask_again)
            another = query if options.site else f"site:{follow_site} {query}"
            if engines and asyncio.get_running_loop().time() < deadline:
                additional = await self._ask_engines(another, options, engines, deadline=deadline)
        if all(o.payload is None for o in (*outcomes, *additional)):
            return _failed_search(query, requested, outcomes)
        response = await self._fused_response(
            query,
            sent,
            options,
            requested,
            outcomes,
            comparison_candidates=comparison_candidates,
            additional=additional,
            additional_site=follow_site,
            subject=subject,
        )
        if self._cache and cacheable:
            notice = (
                follow_up_notice(follow_site)
                if follow_site and additional and all(o.answered for o in additional)
                else None
            )
            await self._cache.put_search(query, options, response, day=cache_day, notice=notice)
        return response

    async def _comparison(
        self, query: str, options: SearchOptions, reports: list[SearchResponse]
    ) -> SearchResponse:
        groups = [comparison.listings(r) for r in reports]
        warnings = list(dict.fromkeys(w for r in reports for w in r.warnings))
        warnings += [
            f"Comparison query returned no results: {r.query}" for r in reports if not r.results
        ]
        ordered = comparison.interleave(groups)
        documents = None
        if options.deep and self._engine is not None:
            first = [
                r.url
                for r in ordered[: self.settings.deep_results]
                if not (options.scrape_top and table_url(r.url))
            ]
            async with self._deep_slots:
                reads = await read_pages(
                    self._engine,
                    first,
                    self.settings.deep_timeout_s,
                    verify_dates=bool(options.time_range),
                )
            documents = reads.documents
            pages, notes = page_evidence(reads.documents, len(first), gaps=reads.gaps)
            warnings.extend(notes)
            # Preserve coverage across items while moving failed reads down within each item.
            groups = [
                tuple(
                    sorted(
                        group,
                        key=lambda result: result.url in pages and not pages[result.url].readable,
                    )
                )
                for group in groups
            ]
            ordered = comparison.interleave(groups)
            by_url = {r.url: report.query for report in reversed(reports) for r in report.results}
            ordered = await asyncio.to_thread(annotate, ordered, reads, pages, by_url)
        elif options.deep:
            warnings.append("deep requires a configured scrape engine.")
        if options.time_range:
            ordered, constraints = await self._time_window(ordered, options.time_range, documents)
            warnings.extend(constraints)
        results, notes = await self._scrape_top(
            ordered[: options.max_results], options.scrape_top, fallback=options.fallback
        )
        return SearchResponse(
            query=query,
            results=results,
            engines=comparison.health(reports),
            warnings=(*warnings, *notes),
        )

    async def _fused_response(  # noqa: PLR0913 - replay supplies each recorded form separately
        self,
        query: str,
        sent: str,
        options: SearchOptions,
        requested: tuple[str, ...],
        outcomes: tuple[EngineOutcome, ...],
        *,
        comparison_candidates: bool = False,
        additional: tuple[EngineOutcome, ...] = (),
        additional_site: str | None = None,
        subject: SubjectSite | None = None,
    ) -> SearchResponse:
        lists, extra = engine_lists(outcomes), engine_lists(additional)
        off_topic = topicality(query, lists, extra, additional_site)
        health, failed = form_health(
            outcomes,
            additional,
            off_topic,
            uses_syntax=has_search_syntax(sent) or bool(additional_site and additional),
        )
        model = self._model()
        if model_applies(model, requested, frozenset(failed)) and model is not None:
            # Ties in the formula go to the engine listed first; the model was trained with
            # the lists in its own engine order.
            lists.sort(key=lambda item: model.engines.index(item.engine))
            extra.sort(key=lambda item: model.engines.index(item.engine))
        active_site = site_filter(query, options.site)
        if subject is None:
            subject = resolve_site(query, lists)
        all_fused = fuse(
            lists,
            additional=extra,
            additional_site=additional_site,
            terms=site_content_words(query) if active_site.active else frozenset(),
        )
        if active_site.active:
            fused = tuple(item for item in all_fused if active_site.allows(item.result.url))
            dropped = len(
                merge_same_pages(
                    tuple(item for item in all_fused if not active_site.allows(item.result.url))
                )
            )
        else:
            fused, dropped = all_fused, 0
        # The ranker sees the query as the engines did, with the site: prefix the site
        # option adds: that is how a site-restricted query looked in training. It ranks the
        # off-topic engine's pages as it was trained to; pages only off-topic engines listed
        # are then left out while shared pages keep their place.
        ordered, omitted, unread, documents = await self._ordered(
            sent, fused, requested, frozenset(failed), options, off_topic, site=subject.host
        )
        # Date the combined comparison once, after interleaving distinct URLs (and any
        # deep reads). Keeping its candidates also lets later rows fill filtered slots.
        ordered = site_listings(query, ordered, active_site, lang=options.lang)
        constraints: tuple[str, ...] = ()
        if options.time_range and not comparison_candidates:
            ordered, constraints = await self._time_window(ordered, options.time_range, documents)
        shown = ordered if comparison_candidates else ordered[: options.max_results]
        dropped_note = (
            _dropped_site_note(dropped, active_site)
            if dropped and len(shown) < options.max_results
            else ()
        )
        results, warnings = await self._scrape_top(
            shown, options.scrape_top, fallback=options.fallback
        )
        follow_note = (follow_up_notice(additional_site),) if additional and additional_site else ()
        return SearchResponse(
            query=query,
            results=results,
            engines=health,
            requested_results=options.max_results,
            warnings=(*follow_note, *dropped_note, *constraints, *unread, *warnings),
            topic_notes=_off_topic_notes(omitted, requested, len(ordered), options),
        )

    async def _time_window(
        self,
        rows: tuple[SearchResult, ...],
        window: TimeRange,
        documents: Mapping[str, Document] | None,
    ) -> tuple[tuple[SearchResult, ...], tuple[str, ...]]:
        if documents is None and self._engine is not None:
            # The same bounded public glances as deep search. A deep search reuses
            # its reads; candidates beyond the read budget remain unverified.
            first = [r.url for r in rows[: self.settings.deep_results]]
            async with self._deep_slots:
                reads = await read_pages(
                    self._engine, first, self.settings.deep_timeout_s, verify_dates=True
                )
            documents = reads.documents
        return restrict_time(rows, window, documents or {})

    async def _ordered(
        self,
        query: str,
        fused: tuple[FusedResult, ...],
        requested: tuple[str, ...],
        failed: frozenset[str],
        options: SearchOptions,
        off_topic: frozenset[str] = frozenset(),
        *,
        site: str | None = None,
    ) -> tuple[
        tuple[SearchResult, ...],
        tuple[FusedResult, ...],
        tuple[str, ...],
        Mapping[str, Document] | None,
    ]:
        """Every kept result, best first; a deep search reads its first results to decide."""
        model = self._model()
        ordered, omitted = keep_on_topic(
            rank(query, fused, requested, failed, model=model, site=site), off_topic
        )
        if not options.deep:
            return tuple(f.listing() for f in ordered), omitted, (), None
        if self._engine is None:
            return (
                tuple(f.listing() for f in ordered),
                omitted,
                ("deep requires a configured scrape engine.",),
                {},
            )
        first = [
            f.result.url
            for f in ordered[: self.settings.deep_results]
            if not (options.scrape_top and table_url(f.result.url))
        ]
        if not first:
            return tuple(f.listing() for f in ordered), omitted, (), {}
        async with self._deep_slots:
            reads = await read_pages(
                self._engine,
                first,
                self.settings.deep_timeout_s,
                verify_dates=bool(options.time_range),
            )
        # A read that timed out or met a rate limit says nothing about the page.
        pages, warnings = page_evidence(reads.documents, len(first), gaps=reads.gaps)
        reranked = rank(query, fused, requested, failed, pages=pages, model=model, site=site)
        kept, omitted = keep_on_topic(reranked, off_topic)
        results = tuple(f.listing() for f in kept)
        return (
            await asyncio.to_thread(annotate, results, reads, pages, query),
            omitted,
            warnings,
            reads.documents,
        )

    async def _refresh_cached_pages(
        self, response: SearchResponse, count: int, *, fallback: bool | None
    ) -> SearchResponse:
        if not count or self._engine is None:
            return response
        from hearth.engine.adapters.official_register import (  # noqa: PLC0415
            refresh_search_attachment,
        )

        stale = {
            i
            for i, result in enumerate(response.results[:count])
            if result.document is not None and refresh_search_attachment(result.document)
        }
        if not stale:
            return response
        pending = tuple(
            result.model_copy(update={"document": None}) if i in stale else result
            for i, result in enumerate(response.results)
        )
        results, _ = await self._scrape_top(pending, count, fallback=fallback)
        return response.model_copy(update={"results": results})

    async def _scrape_top(
        self,
        results: tuple[SearchResult, ...],
        count: int,
        *,
        table_query: str | None = None,
        fallback: bool | None = None,
    ) -> tuple[tuple[SearchResult, ...], tuple[str, ...]]:
        """Read the first `count` results; `fallback` as `scrape` takes it (None: config)."""
        if not count:
            return results, ()
        if self._engine is None:
            return results, ("scrape_top requires a configured scrape engine.",)
        engine = self._engine
        options = ScrapeOptions(fallback=fallback)
        tasks = {}
        for i, r in enumerate(results[:count]):
            if table_url(r.url):
                # Attach rows only after cache retrieval and final ranking. Old cached
                # listings may still carry a whole file or a size refusal.
                if table_query:
                    with focused(table_query, TABLE_RESULT_LIMIT):
                        tasks[i] = asyncio.create_task(engine.scrape(r.url, options))
            elif r.document is None:
                tasks[i] = asyncio.create_task(engine.scrape(r.url, options))
        try:
            await asyncio.gather(*tasks.values())
        finally:
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        return tuple(
            r.model_copy(update={"document": tasks[i].result() if i in tasks else None})
            if i in tasks or (i >= count and r.document is not None)
            else r
            for i, r in enumerate(results)
        ), ()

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
            return SearchResponse(
                query=query,
                warnings=(f"Search query failed ({type(exc).__name__}); check daemon logs.",),
            ).for_limit((options or SearchOptions()).max_results)

    async def _ask_engines(
        self,
        query: str,
        options: SearchOptions,
        engines: tuple[str, ...],
        on_answer: Callable[[tuple[EngineList, ...]], None] | None = None,
        *,
        deadline: float | None = None,
    ) -> tuple[EngineOutcome, ...]:
        """One search is one paced query: a slot and a start, then every engine at once.

        An engine still silent `straggler_wait_s` after the start is given up once most of
        the engines have answered with results; its request is ended and it is reported as
        late. With fewer answers the search goes on waiting, one answer at a time.
        """
        queries = engine_queries(query, engines)
        language = engine_language(query, options)
        # Slots and start spacing are shared by all callers of the daemon-owned client.
        tasks: list[asyncio.Task[EngineOutcome]] = []
        began = asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout_at(deadline), self._query_slots:
                await self._pace()
                tasks = [
                    asyncio.create_task(
                        self._ask_engine(queries[engine], language, options, engine)
                    )
                    for engine in engines
                ]
                if on_answer is not None:
                    for task in tasks:
                        task.add_done_callback(lambda _: on_answer(_answered(tasks)))
                prioritize = (
                    frozenset(engines) in _FAST_MIXES
                    and options.site is None
                    and options.engines is None
                    and not options.deep
                    and not has_search_syntax(query)
                )
                try:
                    wait_s = await self._enough(tasks, prioritize)
                finally:
                    late = [task for task in tasks if not task.done()]
                    for task in late:
                        task.cancel()
                    await asyncio.gather(*late, return_exceptions=True)
        except TimeoutError:
            if not tasks:
                return ()  # The shared queue or start pacing used the remaining budget.
            wait_s = asyncio.get_running_loop().time() - began
        return tuple(
            _late(engine, wait_s) if task.cancelled() else task.result()
            for engine, task in zip(engines, tasks, strict=True)
        )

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

    async def _enough(self, tasks: list[asyncio.Task[EngineOutcome]], prioritize: bool) -> float:
        """Give a qualified set of early answers a grace, within the ordinary wait."""
        loop = asyncio.get_running_loop()
        began = loop.time()
        ordinary = began + self.settings.straggler_wait_s
        most = len(tasks) // 2 + 1
        cutoff = ordinary
        done: set[asyncio.Task[EngineOutcome]] = set()
        pending = set(tasks)
        while pending:
            now = loop.time()
            if prioritize and now < cutoff:
                cutoff = self._early_cutoff(done, began, now, cutoff)
            if now >= cutoff and sum(map(_has_results, done)) >= most:
                return now - began
            answered, pending = await asyncio.wait(
                pending,
                timeout=(cutoff - now) if now < cutoff else None,
                return_when=asyncio.FIRST_COMPLETED,
            )
            done |= answered
        return self.settings.straggler_wait_s

    @staticmethod
    def _early_cutoff(
        done: set[asyncio.Task[EngineOutcome]], began: float, now: float, cutoff: float
    ) -> float:
        names = {
            outcome.engine
            for task in done
            if _has_results(task)
            and (outcome := task.result()).payload is not None
            and outcome.engine not in dict(outcome.payload.unresponsive_engines)
        }
        if len(names) >= 4 and names >= _FAST_CORE:
            return min(cutoff, now + _FAST_FOUR_GRACE_S)
        if names >= _FAST_MAJORITY:
            return min(cutoff, max(began + _FAST_MAJORITY_MIN_S, now + _FAST_MAJORITY_GRACE_S))
        return cutoff

    async def _ask_engine(
        self, query: str, language: str | None, options: SearchOptions, engine: str
    ) -> EngineOutcome:
        params = {"format": "json", "q": query, "pageno": "1", "engines": engine}
        # No categories: SearXNG adds every engine of a named category to an engines= list.
        optional = {"language": language, "time_range": options.time_range}
        params.update({name: value for name, value in optional.items() if value is not None})
        try:
            response = await self._http.get("/search", params=params)
            response.raise_for_status()
            return EngineOutcome(engine, SearchPayload.model_validate(response.json()))
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            return _failure(engine, exc)


def _dropped_site_note(dropped: int, active_site: SiteFilter) -> tuple[str, ...]:
    """One-line notice when site filtering drops off-site results and leaves fewer than asked."""
    noun = (
        "1 result from another site was"
        if dropped == 1
        else f"{dropped} results from other sites were"
    )
    target = " or ".join(f"site:{host}" for host in active_site.hosts)
    return (f"{noun} dropped for {target}.",)


def _join_names(names: Sequence[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _off_topic_notes(
    omitted: Sequence[FusedResult],
    requested: Sequence[str],
    remaining: int,
    options: SearchOptions,
) -> tuple[str, ...]:
    """Explain left-out off-topic pages, and name a next step when fewer than three remain."""
    if not omitted:
        return ()
    seen = {engine for item in omitted for engine, _ in item.ranks}
    engines = [name for name in requested if name in seen]
    count = len(omitted)
    noun = "1 result" if count == 1 else f"{count} results"
    verb = "was" if count == 1 else "were"
    source = f" from {_join_names(engines)}" if engines else ""
    notes = [f"{noun}{source} {verb} left out: none shared a topic word with the query."]
    if remaining < 3:
        step = (
            "Try a different lang value, or fewer or different words."
            if options.lang
            else "Try a lang value, or fewer or different words."
        )
        if remaining == 0:
            notes.append(f"No on-topic results remained. {step}")
        else:
            left = "1 result" if remaining == 1 else f"{remaining} results"
            notes.append(f"Only {left} remained. {step}")
    return tuple(notes)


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


def _late(engine: str, wait_s: float) -> EngineOutcome:
    logger.info(
        {
            "operation": "diagnostic",
            "event": "search_engine_late",
            "engine": engine,
            "wait_s": round(wait_s, 3),
        }
    )
    return EngineOutcome(engine, stopped_after_s=wait_s)


def _failure(engine: str, exc: Exception) -> EngineOutcome:
    logger.warning(
        {
            "operation": "diagnostic",
            "event": "search_backend_failed",
            "engine": engine or None,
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


def _failed_search(
    query: str, requested: tuple[str, ...], failures: tuple[EngineOutcome, ...]
) -> SearchResponse:
    """Every request failed: the backend, not one engine, is the problem."""
    if all(f.connection_failed for f in failures):
        warning = (
            "Search backend unavailable. For local search, start Docker Desktop or Docker Engine"
            " and run hearth setup. For your own SearXNG, start that server."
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
