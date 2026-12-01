"""One page listed twice under two addresses: merged into one result. Pure functions.

Two rules, both keeping the better-placed row and merging engines, ranks and date:

1. Added query parameters: `hearth search "jak odnowić dowód osobisty Kraków wniosek" -n 6`
   listed `https://www.bip.krakow.pl/?dok_id=66764` first and the same page as
   `?dok_id=66764&lid=1000188164&vReg=2` fifth (2026-11-30). Two results with the same host,
   port, path and title where one address's query parameters include all of the other's merge
   under the shorter address. Different parameter values, titles or paths stay apart.
2. Leading `www.` (L15): `Canada Budget 2024 full report pdf site:budget.canada.ca` listed
   `https://www.budget.canada.ca/2024/report-rapport/budget-2024.pdf` first and
   `https://budget.canada.ca/2024/report-rapport/budget-2024.pdf` second (2026-11-30) with
   different titles. Two HTTP(S) results whose addresses differ only by a leading `www.` on
   the host (scheme-insensitive, same port, path and query) merge under the better-placed
   row's address. No other subdomain and no different path or query is merged.
"""

from collections.abc import Sequence
from dataclasses import replace
from urllib.parse import parse_qsl, urlsplit

from hearth.search.fusion import FusedResult

type _AddressKey = tuple[str, int | None, str, str]
type _QueryKey = tuple[str, int | None, str, str]


def _bare_host(host: str) -> str:
    """Strip one leading `www.` when at least two domain labels remain."""
    return host.removeprefix("www.") if host.startswith("www.") and "." in host[4:] else host


def _url_parts(url: str) -> tuple[str, int | None, str, str] | None:
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return None
    if scheme not in {"http", "https"} or not host:
        return None
    if (scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    return host, port, parts.path or "/", parts.query


def _merged(kept: FusedResult, other: FusedResult, url: str) -> FusedResult:
    result = kept.result.model_copy(
        update={
            "url": url,
            "title": kept.result.title or other.result.title,
            "snippet": kept.result.snippet or other.result.snippet,
            "engines": tuple(sorted({*kept.result.engines, *other.result.engines})),
            "published": kept.result.published or other.result.published,
        }
    )
    seen = {engine for engine, _ in kept.ranks}
    ranks = (*kept.ranks, *(rank for rank in other.ranks if rank[0] not in seen))
    snippet_engine = kept.snippet_engine if kept.result.snippet else other.snippet_engine
    return replace(kept, result=result, ranks=ranks, snippet_engine=snippet_engine)


def merge_same_pages(ordered: Sequence[FusedResult]) -> tuple[FusedResult, ...]:
    """The same order, each page once: at the better place, merging engines."""
    kept: list[FusedResult] = []
    by_address: dict[_AddressKey, int] = {}
    by_query: dict[_QueryKey, list[tuple[int, frozenset[tuple[str, str]]]]] = {}
    for item in ordered:
        parsed = _url_parts(item.result.url)
        if parsed is None:
            kept.append(item)
            continue
        host, port, path, query = parsed
        address = (_bare_host(host), port, path, query)
        if (index := by_address.get(address)) is not None:
            kept[index] = _merged(kept[index], item, kept[index].result.url)
            continue
        title = " ".join(item.result.title.casefold().split())
        if not title:
            by_address[address] = len(kept)
            kept.append(item)
            continue
        qkey = (host, port, path, title)
        params = frozenset(parse_qsl(query, keep_blank_values=True))
        for slot, (index, other) in enumerate(by_query.get(qkey, ())):
            if params <= other or other <= params:
                # Strictly fewer parameters takes the shorter URL; equal sets keep the better row.
                fewer, shorter = (
                    (params, item.result.url)
                    if len(params) < len(other)
                    else (other, kept[index].result.url)
                )
                kept[index] = _merged(kept[index], item, shorter)
                by_query[qkey][slot] = (index, fewer)
                by_address[address] = index
                break
        else:
            index = len(kept)
            by_address[address] = index
            by_query.setdefault(qkey, []).append((index, params))
            kept.append(item)
    return tuple(kept)
