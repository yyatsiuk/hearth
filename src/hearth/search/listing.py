"""Rank engine listings and read result pages within one client's shared deep-search limit."""

import asyncio
import re
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime

from hearth.config import SearchSettings
from hearth.models import (
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
    TimeRange,
)
from hearth.ports import ScrapeEngine
from hearth.reading.focus import TABLE_RESULT_LIMIT, focused, table_url
from hearth.request_context import checking_page_date
from hearth.search import comparison
from hearth.search.deep import DeepReads, Enough, annotate, page_evidence, read_pages
from hearth.search.forms import (
    EngineOutcome,
    engine_lists,
    form_health,
    has_site_results,
    topicality,
)
from hearth.search.full_read import Question, Settled, settle
from hearth.search.fusion import EngineList, FusedResult, fuse
from hearth.search.listing_filters import restrict_time, site_listings, top_settled
from hearth.search.parsing import (
    SiteFilter,
    has_search_syntax,
    letter_language,
    phrase_patterns,
    prefer_phrases,
    site_content_words,
    site_filter,
)
from hearth.search.ranker import model_applies, model_for_choice, packaged_model, rank
from hearth.search.same_page import merge_same_pages
from hearth.search.topic import keep_on_topic
from hearth.search.trees import TreeModel


class Listing:
    def __init__(
        self,
        settings: SearchSettings | None,
        *,
        engine: ScrapeEngine | None = None,
        model: Callable[[], TreeModel | None] = packaged_model,
    ) -> None:
        self._settings = settings or SearchSettings()
        self._engine = engine
        self._model = model
        # Two deep searches read at a time, so a batch does not queue a hundred pages at
        # once and lose them all to the deadline.
        self._deep_slots = asyncio.Semaphore(2)

    async def comparison(
        self, query: str, options: SearchOptions, reports: list[SearchResponse]
    ) -> SearchResponse:
        groups = [comparison.listings(r) for r in reports]
        warnings = list(dict.fromkeys(w for r in reports for w in r.warnings))
        warnings += [
            f"Comparison query returned no results: {r.query}" for r in reports if not r.results
        ]
        ordered = comparison.interleave(groups)
        reads: DeepReads | None = None
        question: Question | None = None
        if options.deep and self._engine is not None:
            first = [
                r.url
                for r in ordered[: self._settings.deep_results]
                if not (options.scrape_top and table_url(r.url))
            ]
            reads = await self._deep_reads(first, options)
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
            question = {r.url: report.query for report in reversed(reports) for r in report.results}
            ordered = await asyncio.to_thread(annotate, ordered, reads, pages, question)
        elif options.deep:
            warnings.append("deep requires a configured scrape engine.")
        window, today = options.time_range, None
        if window:
            reads = await self._window_reads(ordered, options, reads)
            today = datetime.now(UTC).date()
        settled, notes = await self._shown(
            ordered,
            reads,
            options,
            window=window,
            today=today,
            limit=options.max_results,
            question=question,
        )
        return SearchResponse(
            query=query,
            results=settled.results,
            engines=comparison.health(reports),
            window_check=(window, today, settled.outside, len(warnings))
            if window and today
            else None,
            warnings=(*warnings, *notes),
        )

    async def fuse(  # noqa: PLR0913 - shared with the offline ranking replay
        self,
        query: str,
        sent: str,
        options: SearchOptions,
        requested: tuple[str, ...],
        outcomes: tuple[EngineOutcome, ...],
        *,
        comparison_candidates: bool = False,
        additional: tuple[EngineOutcome, ...] = (),
        disabled: tuple[str, ...] = (),
    ) -> SearchResponse:
        off_topic = topicality(
            query,
            engine_lists(outcomes, include_failed=True),
            engine_lists(additional, include_failed=True),
        )
        phrases = phrase_patterns(query)
        health, failed = form_health(
            outcomes,
            additional,
            off_topic,
            phrases=phrases,
            uses_syntax=has_search_syntax(sent),
            suggest_language=not options.lang and letter_language(query) is not None,
        )
        active_site = site_filter(query, options.site)
        # For unquoted inline scopes the content filter needs the matching excerpt too.
        # Quoted listings retain their title and snippet witnesses for phrase ordering.
        scoped_words = options.site or (active_site.inline and not phrases)
        terms = site_content_words(query) if scoped_words else frozenset()
        all_fused, model = self._fused(
            engine_lists(outcomes),
            engine_lists(additional),
            active_site,
            requested,
            failed,
            disabled,
            terms,
            phrases,
        )
        fused, dropped = _on_site(all_fused, active_site)
        ordered, omitted, unread, reads = await self._ordered(
            sent, fused, requested, failed, options, off_topic, phrases, model
        )
        # Date the combined comparison once, after interleaving distinct URLs (and any
        # deep reads). Keeping its candidates also lets later rows fill filtered slots.
        ordered = site_listings(query, ordered, active_site, lang=options.lang)
        window, today = None if comparison_candidates else options.time_range, None
        if options.time_range:
            ordered = _with_engine_dates(ordered, all_fused)
        if window:
            # Quoted phrases reorder after the date check and full reads of the top can backfill
            # from rows past it; either needs every candidate's date.
            reads = await self._window_reads(
                ordered, options, reads, release_early=not phrases and not options.scrape_top
            )
            today = datetime.now(UTC).date()
        settled, warnings = await self._shown(
            ordered,
            reads,
            options,
            window=window,
            today=today,
            phrases=query,
            limit=None if comparison_candidates else options.max_results,
            question=sent if options.deep else None,
        )
        results = settled.results
        dropped_note = (
            _dropped_site_note(dropped, active_site) if len(results) < options.max_results else ()
        )
        return SearchResponse(
            query=query,
            results=results,
            engines=health,
            requested_results=options.max_results,
            warnings=(*dropped_note, *unread, *warnings),
            window_check=(window, today, settled.outside, len(dropped_note))
            if window and today
            else None,
            topic_notes=_off_topic_notes(omitted, requested, settled.remaining, options),
        )

    def _fused(  # noqa: PLR0913, PLR0917 - one call site; each argument is its own fusion input
        self,
        lists: list[EngineList],
        extra: list[EngineList],
        site: SiteFilter,
        requested: tuple[str, ...],
        failed: frozenset[str],
        disabled: tuple[str, ...],
        terms: frozenset[str],
        phrases: tuple[re.Pattern[str], ...],
    ) -> tuple[tuple[FusedResult, ...], TreeModel | None]:
        # The model learned positions from one query per engine. Across two forms the
        # positions are minima, so combine them with the ordinary fusion formula (R03).
        combined = bool(extra) and has_site_results(lists, site) and has_site_results(extra, site)
        model = None if combined else model_for_choice(self._model(), disabled)
        if model_applies(model, requested, failed) and model is not None:
            lists = sorted(lists, key=lambda item: model.engines.index(item.engine))
            extra = sorted(extra, key=lambda item: model.engines.index(item.engine))
        return fuse(lists, additional=extra, terms=terms, phrases=phrases), model

    async def _window_reads(
        self,
        rows: tuple[SearchResult, ...],
        options: SearchOptions,
        reads: DeepReads | None,
        *,
        release_early: bool = False,
    ) -> DeepReads | None:
        """The glances that date the first rows, unless a deep search already took them.

        With `release_early`, the reads still out are dropped once `max_results` rows are
        confirmed inside the window ahead of all of them: they cannot change what is shown.
        """
        if reads is None and self._engine is not None:
            first = [r.url for r in rows[: self._settings.deep_results]]
            enough = (
                top_settled(rows, options.time_range, options.max_results, asked=frozenset(first))
                if release_early and options.time_range
                else None
            )
            token = checking_page_date.set(True)
            try:
                reads = await self._deep_reads(first, options, enough)
            finally:
                checking_page_date.reset(token)
        return reads

    async def _shown(  # noqa: PLR0913 - the two search paths share it; each argument differs
        self,
        rows: tuple[SearchResult, ...],
        reads: DeepReads | None,
        options: SearchOptions,
        *,
        window: TimeRange | None,
        today: date | None,
        limit: int | None,
        question: Question | None,
        phrases: str | None = None,
    ) -> tuple[Settled, tuple[str, ...]]:
        """Date, order and cut the candidates, then attach the first full reads.

        The date check and passage came from a glance and the attached body from another read;
        `settle` redoes them from the body when the two differ (full_read.py).
        """

        def present(
            candidates: tuple[SearchResult, ...], evidence: DeepReads | None
        ) -> tuple[tuple[SearchResult, ...], int]:
            outside = 0
            if window and today:
                candidates, outside = restrict_time(
                    candidates,
                    window,
                    evidence.documents if evidence is not None else None,
                    date_gaps=evidence.date_gaps if evidence is not None else None,
                    today=today,
                )
            return (candidates if phrases is None else prefer_phrases(phrases, candidates)), outside

        count = options.scrape_top

        async def attach(
            top: tuple[SearchResult, ...], replacing: bool
        ) -> tuple[SearchResult, ...]:
            fallback = False if replacing else options.fallback
            return (await self._scrape_top(top, count, fallback=fallback))[0]

        if reads is None or not count or self._engine is None:
            ordered, outside = present(rows, reads)
            shown = ordered if limit is None else ordered[:limit]
            results, notes = await self._scrape_top(shown, count, fallback=options.fallback)
            return Settled(results, outside, len(ordered)), notes
        settled = await settle(
            rows,
            reads,
            present=present,
            attach=attach,
            deadline=asyncio.get_running_loop().time() + self._settings.deep_timeout_s,
            limit=limit,
            count=count,
            question=question,
        )
        if any(row.full_read_deferred for row in settled.results):
            return settled, (
                "The date check changed the top results. Some full reads were skipped.",
            )
        return settled, ()

    async def _deep_reads(
        self, urls: list[str], options: SearchOptions, enough: Enough | None = None
    ) -> DeepReads:
        assert self._engine is not None
        async with self._deep_slots:
            return await read_pages(
                self._engine,
                urls,
                self._settings.deep_timeout_s,
                verify_dates=bool(options.time_range),
                enough=enough,
            )

    async def _ordered(  # noqa: PLR0913, PLR0917 - one call site; each argument is a ranking input
        self,
        query: str,
        fused: tuple[FusedResult, ...],
        requested: tuple[str, ...],
        failed: frozenset[str],
        options: SearchOptions,
        off_topic: frozenset[str],
        phrases: tuple[re.Pattern[str], ...],
        model: TreeModel | None,
    ) -> tuple[
        tuple[SearchResult, ...],
        tuple[FusedResult, ...],
        tuple[str, ...],
        DeepReads | None,
    ]:
        """Every kept result, best first; a deep search reads its first results to decide."""
        ordered, omitted = keep_on_topic(
            rank(query, fused, requested, failed, model=model), off_topic, phrases
        )
        if not options.deep:
            return tuple(f.listing() for f in ordered), omitted, (), None
        if self._engine is None:
            return (
                tuple(f.listing() for f in ordered),
                omitted,
                ("deep requires a configured scrape engine.",),
                None,
            )
        first = [
            f.result.url
            for f in ordered[: self._settings.deep_results]
            if not (options.scrape_top and table_url(f.result.url))
        ]
        if not first:
            return tuple(f.listing() for f in ordered), omitted, (), DeepReads({}, {})
        reads = await self._deep_reads(first, options)
        # A read that timed out or met a rate limit says nothing about the page.
        pages, warnings = page_evidence(reads.documents, len(first), gaps=reads.gaps)
        reranked = rank(query, fused, requested, failed, pages=pages, model=model)
        kept, omitted = keep_on_topic(reranked, off_topic, phrases)
        results = tuple(f.listing() for f in kept)
        return (
            await asyncio.to_thread(annotate, results, reads, pages, query),
            omitted,
            warnings,
            reads,
        )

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
            elif r.document is None and not r.full_read_deferred:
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

    async def attach(
        self, response: SearchResponse, options: SearchOptions, query: str
    ) -> SearchResponse:
        """Read the requested pages after cache retrieval, augmentation and the final cut."""
        if not options.scrape_top or self._engine is None:
            return response
        # A primary listing can have entered the requested top pages after the engine search.
        results, _ = await self._scrape_top(
            response.results, options.scrape_top, table_query=query, fallback=options.fallback
        )
        return response.model_copy(update={"results": results})


def _on_site(
    fused: tuple[FusedResult, ...], site: SiteFilter
) -> tuple[tuple[FusedResult, ...], int]:
    if not site.active:
        return fused, 0
    kept = tuple(item for item in fused if site.allows(item.result.url))
    dropped = tuple(item for item in fused if not site.allows(item.result.url))
    return kept, len(merge_same_pages(dropped))


def _with_engine_dates(
    ordered: tuple[SearchResult, ...], fused: Sequence[FusedResult]
) -> tuple[SearchResult, ...]:
    """Carry each engine's own date to the time-window step, which names it but never trusts it.

    A listing drops it (FusedResult.listing); a search without a window never needs it.
    """
    dates = {f.result.url: f.result.published for f in reversed(fused) if f.result.published}
    return tuple(
        r.model_copy(update={"engine_date": dates[r.url]}) if r.url in dates else r for r in ordered
    )


def _dropped_site_note(dropped: int, active_site: SiteFilter) -> tuple[str, ...]:
    """One-line notice when site filtering drops off-site results and leaves fewer than asked."""
    if not dropped:
        return ()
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
