"""Merge per-engine result lists into one ranked list; pure functions of their input.

The score is SearXNG's own formula: ``len(ranks) * sum(1 / rank)``, where a rank is the
page's 1-based place in one engine's list after that engine's duplicates are removed. Its
order is the starting point; `ranker.py` reorders it from the per-engine ranks kept here.
"""

import logging
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction

from hearth.models import SearchResult
from hearth.policy import normalize_url
from hearth.search.parsing import RawResult, SiteFilter, on_site, site_word_match
from hearth.snippet_parts import DATES, PASSAGE
from hearth.temporal import without_index_dateline

logger = logging.getLogger(__name__)
# Engines open a snippet with when they last saw the page ("4 days ago · ..."). It reads as
# the page's date (a 2023 paper was "4 days ago") and is stale once the response is cached.
_CRAWL_AGE = re.compile(
    r"^\s*(?:\d+|an?)\s+(?:second|minute|hour|day|week|month|year)s?\s+ago\s+[\u00b7\u2013\u2014|-]\s+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EngineList:
    """One engine's answer, in that engine's order."""

    engine: str
    results: tuple[RawResult, ...]


@dataclass(frozen=True)
class FusedResult:
    result: SearchResult
    # (engine, rank) for every engine that listed the page, in requested engine order.
    ranks: tuple[tuple[str, int], ...]
    snippet_engine: str = ""
    other_snippets: tuple[str, ...] = ()

    def listing(self) -> SearchResult:
        """Engine dates are ranking features, never verified publication dates."""
        snippet = without_index_dateline(self.result.snippet)
        # Only Hearth may introduce these annotated lines after reading the page.
        for marker in (DATES, PASSAGE):
            snippet = snippet.replace("\n" + marker, " " + marker)
        if snippet.startswith((DATES, PASSAGE)):
            snippet = "Engine snippet: " + snippet
        if self.snippet_engine == "yandex":
            # F14 and the stored Serbian snippet both end in a separated ellipsis + control.
            for marker in (" … ещё.", " … још."):
                snippet = snippet.removesuffix(marker)
        return self.result.model_copy(
            update={"snippet": snippet, "published": None, "engine_ranks": dict(self.ranks)}
        )


def best_ranks(
    first: Iterable[tuple[str, int]], other: Iterable[tuple[str, int]]
) -> dict[str, int]:
    """Keep the best observed place of a page's aliases or comparison rows in each engine."""
    ranks = dict(first)
    for engine, rank in other:
        ranks[engine] = min(ranks.get(engine, rank), rank)
    return ranks


@dataclass(frozen=True)
class _Listing:
    engine: str
    rank: int
    raw: RawResult


def _site_allows(url: str, site: str | SiteFilter | None) -> bool:
    if site is None:
        return True
    return site.allows(url) if isinstance(site, SiteFilter) else on_site(url, site)


def fuse(
    lists: Sequence[EngineList],
    limit: int | None = None,
    site: str | SiteFilter | None = None,
    *,
    additional: Sequence[EngineList] = (),
    additional_site: str | None = None,
    terms: frozenset[str] = frozenset(),
) -> tuple[FusedResult, ...]:
    """Best rank per engine across query forms. Only the second form can be scoped alone."""
    order = dict.fromkeys(item.engine for item in (*lists, *additional))
    engine_order = {name: index for index, name in enumerate(order)}
    pages: dict[str, dict[str, _Listing]] = {}
    for group, scope in ((lists, None), (additional, additional_site)):
        for item in group:
            for rank, (url, raw) in enumerate(_engine_pages(item), start=1):
                if not _site_allows(url, scope):
                    continue
                engines = pages.setdefault(url, {})
                best = _Listing(item.engine, rank, raw)
                if old := engines.get(item.engine):
                    excerpt = max((old.raw, raw), key=lambda row: _excerpt_key(row, terms))
                    best = _Listing(item.engine, min(rank, old.rank), excerpt)
                engines[item.engine] = best
    kept = [(url, tuple(ls.values())) for url, ls in pages.items() if _site_allows(url, site)]
    ranked = sorted(kept, key=lambda page: _sort_key(page[0], page[1], engine_order))
    return tuple(_merge(url, listings, terms) for url, listings in ranked[:limit])


def _excerpt_key(raw: RawResult, terms: frozenset[str]) -> tuple[bool, int]:
    # R02/R03: one engine's longer navigation text hid another engine's matching excerpt,
    # and the site relevance filter then removed the page entirely.
    matches = bool(terms) and site_word_match(
        SearchResult(url=raw.url, title=raw.title, snippet=raw.content), terms
    )
    return matches, len(_CRAWL_AGE.sub("", raw.content))


def _engine_pages(item: EngineList) -> Iterator[tuple[str, RawResult]]:
    """Canonical URLs in the engine's own order, each once, at its first place."""
    # SearXNG reorders one engine's list when it merges a duplicate; positions keep the
    # order the engine returned. Fakes and older payloads without positions keep list order.
    ordered = sorted(
        enumerate(item.results),
        key=lambda pair: (min(pair[1].positions, default=pair[0] + 1), pair[0]),
    )
    seen: set[str] = set()
    for _, raw in ordered:
        # SearXNG answers an engine name it does not know with its default engines.
        if raw.engines and item.engine not in raw.engines:
            continue
        try:
            url = normalize_url(raw.url)
        except (ValueError, UnicodeError):
            logger.warning({"operation": "diagnostic", "event": "search_invalid_url"})
            continue
        if url not in seen:
            seen.add(url)
            yield url, raw


def _score(listings: Sequence[_Listing]) -> Fraction:
    # Exact arithmetic so equal scores tie exactly and the tie-breaks decide.
    return len(listings) * sum((Fraction(1, x.rank) for x in listings), Fraction(0))


def _sort_key(
    url: str, listings: Sequence[_Listing], order: dict[str, int]
) -> tuple[Fraction, int, int, str]:
    best_rank = min(x.rank for x in listings)
    first_engine = min(order[x.engine] for x in listings)
    return (-_score(listings), best_rank, first_engine, url)


def _merge(url: str, listings: Sequence[_Listing], terms: frozenset[str]) -> FusedResult:
    # max keeps the first engine on a tie, including when its quote has a UI suffix.
    source = max(listings, key=lambda entry: _excerpt_key(entry.raw, terms))
    snippet, engine = _CRAWL_AGE.sub("", source.raw.content), source.engine
    result = SearchResult(
        title=next((x.raw.title for x in listings if x.raw.title), ""),
        url=url,
        snippet=snippet,
        published=next((x.raw.publishedDate for x in listings if x.raw.publishedDate), None),
        engines=tuple(sorted({x.engine for x in listings})),
        score=float(_score(listings)),
    )
    if terms and source.raw.title and not site_word_match(result, terms):
        result = result.model_copy(update={"title": source.raw.title})
    return FusedResult(
        result=result,
        ranks=tuple((x.engine, x.rank) for x in listings),
        snippet_engine=engine,
        other_snippets=tuple(
            x.raw.content for x in listings if x != source and x.raw.content != source.raw.content
        ),
    )
