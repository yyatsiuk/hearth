"""One page listed twice under two addresses: merged into one result. Pure functions.

`hearth search "jak odnowić dowód osobisty Kraków wniosek" -n 6` listed
`https://www.bip.krakow.pl/?dok_id=66764` first and the same page as
`?dok_id=66764&lid=1000188164&vReg=2` fifth (2026-11-30). Two results are one page when
they share host, path and title and one address's query parameters include all of the
other's: the extra parameters only say how the page was reached. Different values for a
parameter, a different title or a different path keep two results apart.
"""

from collections.abc import Sequence
from dataclasses import replace
from urllib.parse import parse_qsl, urlsplit

from hearth.search.fusion import FusedResult

type _Key = tuple[str, str, str]


def _parts(result: FusedResult) -> tuple[_Key, frozenset[tuple[str, str]]] | None:
    title = " ".join(result.result.title.casefold().split())
    try:
        parts = urlsplit(result.result.url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if not title or not host:
        return None
    return (host, parts.path, title), frozenset(parse_qsl(parts.query, keep_blank_values=True))


def _merged(kept: FusedResult, other: FusedResult, shorter: str) -> FusedResult:
    result = kept.result.model_copy(
        update={
            "url": shorter,
            "engines": tuple(sorted({*kept.result.engines, *other.result.engines})),
            "published": kept.result.published or other.result.published,
        }
    )
    ranks = (*kept.ranks, *(rank for rank in other.ranks if rank not in kept.ranks))
    return replace(kept, result=result, ranks=ranks)


def merge_same_pages(ordered: Sequence[FusedResult]) -> tuple[FusedResult, ...]:
    """The same order, each page once: at the better place, under the shorter address."""
    kept: list[FusedResult] = []
    seen: dict[_Key, list[tuple[int, frozenset[tuple[str, str]]]]] = {}
    for item in ordered:
        parts = _parts(item)
        if parts is None:
            kept.append(item)
            continue
        key, params = parts
        for slot, (index, other) in enumerate(seen.get(key, ())):
            if params <= other or other <= params:
                fewer = params if params <= other else other
                shorter = item.result.url if fewer is params else kept[index].result.url
                kept[index] = _merged(kept[index], item, shorter)
                seen[key][slot] = (index, fewer)
                break
        else:
            seen.setdefault(key, []).append((len(kept), params))
            kept.append(item)
    return tuple(kept)
