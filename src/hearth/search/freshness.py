"""Break period conflicts between topically relevant search results."""

import re
from collections.abc import Mapping, Sequence
from datetime import date

from hearth.models import SearchResult
from hearth.reply_memo import per_reply
from hearth.search.features import PageText, tokenizer, url_words
from hearth.search.fusion import FusedResult
from hearth.temporal import RequestPeriod, StatedPeriod, listing_dates, requested_period

_QUERY_FILL = frozenset(
    {"today", "this", "week", "current", "currently", "latest", "year", "date", "site"}
)


def _priority(request: RequestPeriod, period: StatedPeriod | None) -> tuple[int, date] | None:
    if period is None:
        return None
    stated = period.period
    relation = stated.relation(request.period)
    if request.latest:
        # Effective starts can be old and still apply. Compare the newer known start
        # first. A future edition cannot answer a question about what applies now.
        applicable = relation == 0 or (relation < 0 and not period.bounded)
        return (int(applicable), stated.first if relation <= 0 else date.min)
    if (
        relation == 0
        and stated.first <= request.period.first
        and stated.last >= request.period.last
        and (stated.first, stated.last) != (request.period.first, request.period.last)
    ):
        return None  # A title naming only a year does not identify a particular month.
    if relation < 0 and period.kind == "Effective" and not period.bounded:
        return None
    return (int(relation == 0), date.min)


_requested = per_reply(requested_period)


@per_reply
def _terms(query: str) -> frozenset[str]:
    words = tokenizer(query)(re.sub(r"(?<!\S)site:\S+", "", query, flags=re.I))
    return frozenset(w for w in words if w not in _QUERY_FILL and not w[:1].isdigit())


@per_reply
def _listed(
    query: str, title: str, snippet: str, url: str, published: str | None
) -> tuple[StatedPeriod | None, StatedPeriod | None, bool]:
    """The dates one listing states, and whether it is about the query's subject."""
    listing = SearchResult(title=title, snippet=snippet, url=url, published=published)
    read, terms = tokenizer(query), _terms(query)
    named = set(read(f"{title} {url_words(url)}")) & terms
    shared = named.union(set(read(snippet)) & terms)
    # A date match cannot rescue a page about something else.
    return *listing_dates(listing), len(named) >= 2 and len(shared) * 2 >= len(terms)


def prefer_period(
    query: str,
    ranked: Sequence[FusedResult],
    pages: Mapping[str, PageText],
) -> tuple[FusedResult, ...]:
    request = _requested(query)
    if request is None or len(_terms(query)) < 2:
        return tuple(ranked)
    positions, dated = [], []
    for position, item in enumerate(ranked):
        result = item.result
        page = pages.get(result.url)
        if page is not None and not page.readable:
            continue  # Keep the base ranker's verdict on an unreadable page.
        primary, published, about = _listed(
            query, result.title, result.snippet, result.url, result.published
        )
        stated = (
            (page.period if page else None)
            or primary
            or (page.dated if page else None)
            or published
        )
        # An engine can keep an old dateline on a page that always shows today's rate.
        if stated is not None and stated.kind == "Date":
            continue
        priority = _priority(request, stated)
        if priority is None:
            continue
        # Undated and weakly related results keep their original positions, with stable ties.
        if about:
            positions.append(position)
            dated.append((priority, item))
    if not dated:
        return tuple(ranked)
    ordered = list(ranked)
    for position, (_, item) in zip(
        positions, sorted(dated, key=lambda row: row[0], reverse=True), strict=True
    ):
        ordered[position] = item
    return tuple(ordered)
