"""Search each named item of an explicit comparison, then take one result per item in turn."""

import re
from collections.abc import Sequence
from itertools import zip_longest

from hearth.models import EngineHealth, SearchResponse, SearchResult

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
    if re.search(r'["“”;:]|\d,\d', text):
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
    seen: set[str] = set()
    ordered = []
    for level in zip_longest(*groups):
        for result in level:
            if result is not None and result.url not in seen:
                seen.add(result.url)
                ordered.append(result)
    return tuple(ordered)


def health(replies: Sequence[SearchResponse]) -> tuple[EngineHealth, ...]:
    by_engine: dict[str, EngineHealth] = {}
    for reply in replies:
        for engine in reply.engines:
            if engine.name not in by_engine or not engine.ok:
                by_engine[engine.name] = engine
    return tuple(by_engine.values())
