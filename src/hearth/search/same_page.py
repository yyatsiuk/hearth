"""Keep the best-ranked listing of a page and combine the engines that listed it."""

from collections.abc import Sequence
from dataclasses import replace
from urllib.parse import urlsplit

from hearth.reply_memo import per_reply
from hearth.search.fusion import FusedResult, best_ranks
from hearth.search.page_alias import Alias, UrlParts
from hearth.search.result_copies import content_fields
from hearth.text.urls import route_fragment

type _AddressKey = tuple[str, int | None, str, str, str]
type _FieldsKey = tuple[str, int | None, str, str, str, tuple[str, ...]]


def _url_parts(url: str) -> UrlParts | None:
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
    # A client-side route is part of the page's address; a plain anchor is not (docs/DESIGN.md
    # section 10, Engines and fusion).
    return host, port, parts.path or "/", parts.query, route_fragment(parts.fragment)


@per_reply
def _identity(url: str, title: str, snippet: str) -> tuple[_AddressKey, _FieldsKey, Alias] | None:
    """The address, the address with its title, and what can show one listing to be another."""
    if (parts := _url_parts(url)) is None:
        return None
    host, port, path, query, route = parts
    alias = Alias.of(parts, title, snippet)
    fields = (host, port, path, route, alias.title, content_fields(query))
    return (alias.host, port, path, query, route), fields, alias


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
    ranks = tuple(best_ranks(kept.ranks, other.ranks).items())
    snippet_engine = kept.snippet_engine if kept.result.snippet else other.snippet_engine
    return replace(kept, result=result, ranks=ranks, snippet_engine=snippet_engine)


class _Groups:
    """Matching a third address can establish that two earlier slots are one page."""

    def __init__(self, count: int) -> None:
        self.parent = list(range(count))

    def first(self, index: int) -> int:
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]
        return index

    def join(self, a: int, b: int) -> None:
        left, right = self.first(a), self.first(b)
        self.parent[max(left, right)] = min(left, right)


def merge_same_pages(ordered: Sequence[FusedResult]) -> tuple[FusedResult, ...]:
    """Keep the best slot. Retain each address as evidence until all listings are seen."""
    groups = _Groups(len(ordered))
    addresses: dict[_AddressKey, int] = {}
    fields: dict[_FieldsKey, int] = {}
    aliases: dict[tuple[int | None, str], list[tuple[Alias, int]]] = {}
    for index, item in enumerate(ordered):
        result = item.result
        if (found := _identity(result.url, result.title, result.snippet)) is None:
            continue
        address, key, alias = found
        groups.join(index, addresses.setdefault(address, index))
        if not alias.title:
            continue
        # The same title and a query that differs only in a campaign or click identifier. Any
        # other field may select the page (`?year=2024`), so a row never takes the address of
        # a sibling that has fewer: the quote belongs to the address it was listed under.
        groups.join(index, fields.setdefault(key, index))
        # Only a common title or snippet could establish one of the additional aliases.
        for value in {alias.title, alias.snippet} - {""}:
            matches = aliases.setdefault((alias.port, value), [])
            for previous_alias, previous in matches:
                if groups.first(previous) != groups.first(index) and alias.same_page(
                    previous_alias
                ):
                    groups.join(previous, index)
            matches.append((alias, index))
    kept: dict[int, FusedResult] = {}
    for index, item in enumerate(ordered):
        root = groups.first(index)
        if root == index:
            kept[root] = item
        else:
            kept[root] = _merged(kept[root], item, kept[root].result.url)
    return tuple(kept.values())
