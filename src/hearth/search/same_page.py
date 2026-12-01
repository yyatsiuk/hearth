"""Keep the best-ranked listing of a page and combine the engines that listed it."""

from collections.abc import Sequence
from dataclasses import replace
from urllib.parse import parse_qsl, urlsplit

from hearth.search.fusion import FusedResult
from hearth.search.page_alias import Alias, category_file, dated_category_copy, selectors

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


def _category_articles(ordered: Sequence[FusedResult], groups: _Groups) -> list[int]:
    files: dict[tuple[str, int | None, str], list[tuple[int, bool]]] = {}
    articles: list[int] = []
    for i, row in enumerate(ordered):
        parts = _url_parts(row.result.url)
        if not parts:
            continue
        host, port, path, query = parts
        filename = category_file(path)
        if not filename or (
            query and any(k != "refresh" for k, _ in parse_qsl(query, keep_blank_values=True))
        ):
            continue
        category = path.startswith("/category/")
        matches = files.setdefault((host, port, filename), [])
        for j, other_category in matches:
            if category == other_category:
                continue
            article, wrapper = (j, i) if category else (i, j)
            if dated_category_copy(ordered[article].result, ordered[wrapper].result, filename):
                groups.join(article, wrapper)
                articles.append(article)
        matches.append((i, category))
    return articles


def merge_same_pages(ordered: Sequence[FusedResult]) -> tuple[FusedResult, ...]:
    """Keep the best slot. Retain each address as evidence until all listings are seen."""
    groups = _Groups(len(ordered))
    addresses: dict[_AddressKey, int] = {}
    queries: dict[_QueryKey, list[tuple[int, frozenset[tuple[str, str]]]]] = {}
    aliases: dict[tuple[int | None, str], list[tuple[Alias, int]]] = {}
    shorter: dict[int, tuple[int, str]] = {}
    for index, item in enumerate(ordered):
        parts = _url_parts(item.result.url)
        if not parts:
            continue
        host, port, path, query = parts
        address = (_bare_host(host), port, path, query)
        groups.join(index, addresses.setdefault(address, index))
        alias = Alias.of(parts, item.result)
        if not alias.title:
            continue
        params = frozenset(parse_qsl(query, keep_blank_values=True))
        others = queries.setdefault((host, port, path, alias.title), [])
        for previous, other in others:
            if (params <= other or other <= params) and selectors(params) == selectors(other):
                groups.join(previous, index)
                if params < other:
                    shorter[previous] = min(
                        shorter.get(previous, (len(other), ordered[previous].result.url)),
                        (len(params), item.result.url),
                    )
        others.append((index, params))
        # Only a common title or snippet could establish one of the additional aliases.
        for value in {alias.title, alias.snippet} - {""}:
            matches = aliases.setdefault((port, value), [])
            for previous_alias, previous in matches:
                if groups.first(previous) != groups.first(index) and alias.same_page(
                    previous_alias
                ):
                    groups.join(previous, index)
            matches.append((alias, index))
    articles = _category_articles(ordered, groups)
    preferred = {groups.first(i): i for i in articles}
    kept: dict[int, FusedResult] = {}
    for index, item in enumerate(ordered):
        root = groups.first(index)
        if root == index and root in preferred and index != preferred[root]:
            article = ordered[preferred[root]]
            kept[root] = _merged(article, item, article.result.url)
        elif root == index:
            url = shorter.get(index, (0, item.result.url))[1]
            kept[root] = (
                item
                if url == item.result.url
                else replace(item, result=item.result.model_copy(update={"url": url}))
            )
        elif index != preferred.get(root):
            kept[root] = _merged(kept[root], item, kept[root].result.url)
    return tuple(kept.values())
