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
from functools import lru_cache

from hearth.models import SearchResult
from hearth.reply_memo import per_reply
from hearth.search.parsing import RawResult, SiteFilter, missing_phrase, on_site
from hearth.search.snippet_parts import DATES, PASSAGE, UNDATED, WINDOW, source_text
from hearth.temporal import without_index_dateline
from hearth.text.urls import normalize_url
from hearth.text.words import fold, script_words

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

    def listing(self) -> SearchResult:
        """Engine dates are ranking features, never verified publication dates."""
        snippet = _shown_snippet(self.result.snippet, self.snippet_engine)
        return self.result.model_copy(
            update={"snippet": snippet, "published": None, "engine_ranks": dict(self.ranks)}
        )


@per_reply
def _shown_snippet(snippet: str, engine: str) -> str:
    snippet = without_index_dateline(snippet)
    # Only Hearth may introduce these annotated lines after reading the page.
    markers = (DATES, PASSAGE, WINDOW + UNDATED)
    for marker in markers:
        snippet = snippet.replace("\n" + marker, " " + marker)
    if snippet.startswith(markers):
        snippet = "Engine snippet: " + snippet
    if engine == "yandex":
        # F14 and the stored Serbian snippet both end in a separated ellipsis + control.
        for marker in (" … ещё.", " … још."):
            snippet = snippet.removesuffix(marker)
    return source_text(snippet)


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
    terms: frozenset[str] = frozenset(),
    phrases: Sequence[re.Pattern[str]] = (),
) -> tuple[FusedResult, ...]:
    """Best rank per engine across both forms of an explicitly scoped search.

    `phrases` are the query's quoted phrases (`parsing.phrase_patterns`): of two listings of
    one page, the one that holds more of them is kept before the longer or better covering.
    """
    ranked = _ranked(lists, site, additional=additional, terms=terms, phrases=phrases)
    return tuple(_merge(url, listings, terms, phrases) for url, listings in ranked[:limit])


def ranked_urls(
    lists: Sequence[EngineList], site: str | SiteFilter | None = None
) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """The addresses `fuse` returns, in its order, each with its place in every engine's list."""
    return tuple((url, tuple(x.rank for x in listings)) for url, listings in _ranked(lists, site))


def _ranked(
    lists: Sequence[EngineList],
    site: str | SiteFilter | None = None,
    *,
    additional: Sequence[EngineList] = (),
    terms: frozenset[str] = frozenset(),
    phrases: Sequence[re.Pattern[str]] = (),
) -> list[tuple[str, tuple[_Listing, ...]]]:
    order = dict.fromkeys(item.engine for item in (*lists, *additional))
    engine_order = {name: index for index, name in enumerate(order)}
    pages: dict[str, dict[str, _Listing]] = {}
    for item in (*lists, *additional):
        for rank, (url, raw) in enumerate(_engine_pages(item), start=1):
            engines = pages.setdefault(url, {})
            best = _Listing(item.engine, rank, raw)
            if old := engines.get(item.engine):
                excerpt = max((old.raw, raw), key=lambda row: _excerpt_key(row, terms, phrases))
                best = _Listing(item.engine, min(rank, old.rank), excerpt)
            engines[item.engine] = best
    kept = [(url, tuple(ls.values())) for url, ls in pages.items() if _site_allows(url, site)]
    return sorted(kept, key=lambda page: _sort_key(page[0], page[1], engine_order))


def _excerpt_key(
    raw: RawResult, terms: frozenset[str], phrases: Sequence[re.Pattern[str]]
) -> tuple[int, int, int]:
    # A listing that holds a quoted phrase is the witness for it: another engine's longer
    # excerpt must not erase the only exact quote. Then R02/R03: a longer navigation excerpt
    # can hide the only matching passage, so count distinct query words in the excerpt.
    # Titles and URLs are shared evidence.
    snippet = _CRAWL_AGE.sub("", raw.content)
    covered = len(terms.intersection(script_words(fold(snippet), pairs=True))) if terms else 0
    return _quoted(raw.title, snippet, phrases), covered, len(snippet)


def _quoted(title: str, snippet: str, phrases: Sequence[re.Pattern[str]]) -> int:
    """How many quoted phrases a listing holds in its own title or excerpt.

    The address is left out: every listing merged here has the same one, so it cannot tell
    two of them apart.
    """
    return sum(not missing_phrase((phrase,), title, snippet, "") for phrase in phrases)


@per_reply
def _page_url(url: str) -> str:
    """The canonical address, or nothing for one hearth cannot read."""
    try:
        return normalize_url(url, keep_route=True)
    except (ValueError, UnicodeError):
        logger.warning({"operation": "diagnostic", "event": "search_invalid_url"})
        return ""


def _engine_pages(item: EngineList) -> Iterator[tuple[str, RawResult]]:
    """Canonical URLs in the engine's own order, each once, at its first place.

    A URL names a page by its host, path, query and, when the page is a single-page script's
    route (`#/north`, `#!/south`), that route: two routes are two pages, with their own title
    and quote, and the returned address keeps the route. A plain anchor (`#section`) leaves
    the page the same and is dropped.
    """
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
        url = _page_url(raw.url)
        if url and url not in seen:
            seen.add(url)
            yield url, raw


@lru_cache(maxsize=4096)
def _score(ranks: tuple[int, ...]) -> Fraction:
    # Exact arithmetic so equal scores tie exactly and the tie-breaks decide.
    return len(ranks) * sum((Fraction(1, rank) for rank in ranks), Fraction(0))


def _sort_key(
    url: str, listings: Sequence[_Listing], order: dict[str, int]
) -> tuple[Fraction, int, int, str]:
    ranks = tuple(x.rank for x in listings)
    first_engine = min(order[x.engine] for x in listings)
    return (-_score(ranks), min(ranks), first_engine, url)


def _merge(
    url: str,
    listings: Sequence[_Listing],
    terms: frozenset[str],
    phrases: Sequence[re.Pattern[str]],
) -> FusedResult:
    # Every listing here is one page: the address is exact (host, path, query and client-side
    # route), so one engine's title and another's excerpt both describe that page, and a pair
    # of them cannot be about another. A quoted phrase is the exception: the listing that holds
    # it gives its title and its excerpt together, so the witness is shown as the engine wrote it.
    # max keeps the first engine on a tie, including when its quote has a UI suffix.
    source = max(listings, key=lambda entry: _excerpt_key(entry.raw, terms, phrases))
    snippet, engine = _CRAWL_AGE.sub("", source.raw.content), source.engine
    held = _quoted(source.raw.title, snippet, phrases) > 0
    title = source.raw.title if held else ""
    result = SearchResult(
        title=title or next((x.raw.title for x in listings if x.raw.title), ""),
        url=url,
        snippet=snippet,
        published=next((x.raw.publishedDate for x in listings if x.raw.publishedDate), None),
        engines=tuple(sorted({x.engine for x in listings})),
        score=float(_score(tuple(x.rank for x in listings))),
    )
    return FusedResult(
        result=result,
        ranks=tuple((x.engine, x.rank) for x in listings),
        snippet_engine=engine,
    )
