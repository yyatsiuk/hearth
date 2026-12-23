"""The order a search would return if it ended now, for pages asked before it does end."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from hearth.models import SearchResult
from hearth.search.fusion import EngineList
from hearth.search.topic import content_terms, off_topic_engines, topic_share

# An engine can answer a question with pages about its first word ("how do magnets stick" with
# pages on "DO"), and with one answer in there is no other to compare it with (topic.py). Of the
# pages asked ahead on 50 recorded searches, 66% ended in the final first five without this and
# 76% with it, and the first page was asked for as early (0.70 s against 0.71 s; 2026-12-22).
LIKELY_SHARE = 1 / 3


@dataclass(frozen=True)
class OrderSoFar:
    query: str
    results: tuple[SearchResult, ...]
    # Answers the order rests on: engines that listed something, and not off the topic.
    engines: int

    @property
    def urls(self) -> tuple[str, ...]:
        return tuple(result.url for result in self.results)

    def likely(self, urls: Collection[str]) -> frozenset[str]:
        """Those of `urls` whose listing holds a third of the query's topic words."""
        terms = content_terms(self.query)
        return frozenset(
            result.url
            for result in self.results
            if result.url in urls
            and topic_share(terms, result.title, result.snippet, result.url) >= LIKELY_SHARE
        )


def order_so_far(
    query: str, results: Sequence[SearchResult], lists: Sequence[EngineList]
) -> OrderSoFar:
    off_topic = off_topic_engines(query, lists)
    return OrderSoFar(
        query=query,
        results=tuple(results),
        engines=sum(1 for item in lists if item.results and item.engine not in off_topic),
    )
