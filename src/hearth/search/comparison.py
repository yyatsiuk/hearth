"""Search each named item of an explicit comparison, then take one result per item in turn."""

import re
from collections import defaultdict
from collections.abc import Sequence
from itertools import zip_longest

from hearth.models import EngineHealth, SearchResponse, SearchResult
from hearth.search.fusion import best_ranks
from hearth.search.health import PARTIAL_PREFIX, retry_fact
from hearth.search.phrases import has_quoted_pair
from hearth.search.topic import OFF_TOPIC

_SCOPE = re.compile(r"\s+(?:using|according to|based on|in terms of|in)\s+", re.I)
_LIST = re.compile(
    r"(?P<head>[^,]+\b(?:of|for|between)\s+)(?P<first>[^,]+),\s*"
    r"(?P<second>[^,]+?),?\s+and\s+(?P<third>[^,]+)",
    re.I,
)


def comparison_queries(question: str) -> tuple[str, ...]:
    text = question.strip().rstrip(".?")
    if not (text.lower().startswith("compare ") or text.lower().endswith(", respectively")):
        return ()
    # Keep operators, quoted lists, and numbers containing thousands separators intact.
    if re.search(r'["“”;:]|\d,\d', text) or has_quoted_pair(text):
        return ()
    text = re.sub(r",\s*respectively$", "", text, flags=re.I)
    match = _LIST.fullmatch(text)
    if not match:
        return ()
    head = re.sub(r"^Compare\s+", "", match["head"], flags=re.I)
    last = _SCOPE.split(match["third"], maxsplit=1)
    # Keep the caller's trailing source, units or time constraint on every row.
    suffix = match["third"][len(last[0]) :]
    items = (match["first"].strip(), match["second"].strip(), last[0].strip())
    if any(re.search(r"\band\b|^(?:who|which|whose)\b", item, re.I) for item in items):
        return ()
    if len(set(items)) != 3 or any(not item or len(item.split()) > 9 for item in items):
        return ()
    return tuple(head + item + suffix for item in items)


def interleave(groups: Sequence[Sequence[SearchResult]]) -> tuple[SearchResult, ...]:
    ordered: dict[str, SearchResult] = {}
    for level in zip_longest(*groups):
        for result in level:
            if result is None:
                continue
            first = ordered.setdefault(result.url, result)
            if first is not result:
                ordered[result.url] = first.model_copy(
                    update={
                        "engines": tuple(sorted(set(result.engines).union(first.engines))),
                        "engine_ranks": best_ranks(
                            first.engine_ranks.items(), result.engine_ranks.items()
                        ),
                    }
                )
    return tuple(ordered.values())


def listings(reply: SearchResponse) -> tuple[SearchResult, ...]:
    """Credit each engine for the rows it contributed to before pooling comparison results."""
    excluded = {e.name for e in reply.engines if not e.ok}
    return tuple(
        r.model_copy(
            update={
                "engines": tuple(e for e in r.engines if e not in excluded),
                "engine_ranks": {
                    e: rank for e, rank in r.engine_ranks.items() if e not in excluded
                },
            }
        )
        if excluded.intersection(r.engines)
        else r
        for r in reply.results
    )


def health(replies: Sequence[SearchResponse]) -> tuple[EngineHealth, ...]:
    by_engine: dict[str, list[EngineHealth]] = defaultdict(list)
    for reply in replies:
        for engine in reply.engines:
            by_engine[engine.name].append(engine)
    return tuple(_combined(outcomes) for outcomes in by_engine.values())


def _combined(outcomes: Sequence[EngineHealth]) -> EngineHealth:
    first = outcomes[0]
    if all(e == first for e in outcomes):
        return first
    # A failure on one row does not undo another row's contribution to the answer.
    if any(e.ok or e.reason == OFF_TOPIC for e in outcomes) and any(
        retry_fact(e) for e in outcomes
    ):
        prefix = PARTIAL_PREFIX
    elif any(e.ok for e in outcomes):
        prefix = "comparison searches: "
    else:
        return next((e for e in outcomes if e.reason == OFF_TOPIC), first)
    detail = ", ".join(dict.fromkeys(e.reason or "ok" for e in outcomes))
    return EngineHealth(name=first.name, ok=True, reason=prefix + detail)
