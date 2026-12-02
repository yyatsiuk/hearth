"""Merge per-engine result lists into one ranked list; pure functions of their input.

The score is SearXNG's own formula: ``len(ranks) * sum(1 / rank)``, where a rank is the
page's 1-based place in one engine's list after that engine's duplicates are removed. Its
order is the starting point; `ranker.py` reorders it from the per-engine ranks kept here.
"""

import logging
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction

from hearth.models import SearchResult
from hearth.policy import normalize_url
from hearth.search.parsing import RawResult, SiteFilter, on_site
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
        return self.result.model_copy(update={"snippet": snippet, "published": None})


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
    lists: Sequence[EngineList], limit: int | None = None, site: str | SiteFilter | None = None
) -> tuple[FusedResult, ...]:
    """Merge engine lists given in requested engine order, best first.

    At most ``limit`` results; every result when it is None, for a ranker to reorder.
    """
    order = {item.engine: index for index, item in enumerate(lists)}
    pages: dict[str, list[_Listing]] = {}
    for item in lists:
        for rank, (url, raw) in enumerate(_engine_pages(item), start=1):
            pages.setdefault(url, []).append(_Listing(item.engine, rank, raw))
    # Engines that ignore `site:` or receive plain words (DuckDuckGo) still return off-site
    # pages; the host restriction is enforced here.
    kept = [(url, ls) for url, ls in pages.items() if _site_allows(url, site)]
    ranked = sorted(kept, key=lambda page: _sort_key(page[0], page[1], order))
    return tuple(_merge(url, listings) for url, listings in ranked[:limit])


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


def _merge(url: str, listings: Sequence[_Listing]) -> FusedResult:
    # max keeps the first engine on a tie, including when its quote has a UI suffix.
    snippet, engine = max(
        ((_CRAWL_AGE.sub("", x.raw.content), x.engine) for x in listings),
        key=lambda pair: len(pair[0]),
    )
    result = SearchResult(
        title=next((x.raw.title for x in listings if x.raw.title), ""),
        url=url,
        snippet=snippet,
        published=next((x.raw.publishedDate for x in listings if x.raw.publishedDate), None),
        engines=tuple(sorted({x.engine for x in listings})),
        score=float(_score(listings)),
    )
    return FusedResult(
        result=result, ranks=tuple((x.engine, x.rank) for x in listings), snippet_engine=engine
    )
