"""Evidence from two search listings for an alternate address; no page reads."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl

from hearth.models import SearchResult
from hearth.search.public_suffix import publisher
from hearth.search.words import STOP, tokens
from hearth.temporal import listing_dates

_NUMBERS = re.compile(r"\d+")


def selectors(params: frozenset[tuple[str, str]]) -> frozenset[tuple[str, str]]:
    # A locale, search view or selected comment can change the actual text despite
    # identical listings (pub-119, pub-156 and pub-050 respectively).
    return frozenset(
        (k, v)
        for k, v in params
        if k.casefold() in {"lang", "locale", "search", "q", "page", "id"}
        or k.casefold().endswith("_id")
    )


@dataclass(frozen=True)
class Alias:
    host: str
    port: int | None
    path: str
    query: str
    title: str
    snippet: str

    @classmethod
    def of(cls, parts: tuple[str, int | None, str, str], result: SearchResult) -> Alias:
        host, port, path, query = parts
        return cls(
            host.removeprefix("www."),
            port,
            path,
            query,
            " ".join(result.title.casefold().split()),
            " ".join(result.snippet.split()),
        )

    def same_page(self, other: Alias) -> bool:
        if self.port != other.port or not self.title or not other.title:
            return False
        if self.host != other.host:
            return self._publisher_page(other)
        if not self._same_quote(other):
            return False
        if self.title == other.title:
            return True
        # Some listings put a category in the URL and a site name in the title.
        # Require the same root file, its name in both titles and a full matching passage.
        shorter, longer = sorted((self.path, other.path), key=len)
        name = shorter.lstrip("/").partition(".")[0].casefold()
        return (
            len(self.snippet) >= 160
            and shorter.count("/") == 1
            and "." in shorter
            and longer.endswith(shorter)
            and len(name) >= 4
            and name in self.title.split()
            and name in other.title.split()
        )

    def _same_quote(self, other: Alias) -> bool:
        if not self.snippet or self.snippet != other.snippet:
            return False
        # A shared placeholder or a truncated heading does not identify a document.
        if any(
            t.startswith("link to ") or t.endswith(("...", "…")) for t in (self.title, other.title)
        ):
            return False
        if _NUMBERS.findall(self.path) != _NUMBERS.findall(other.path):
            return False
        left, right = (
            frozenset(parse_qsl(q, keep_blank_values=True)) for q in (self.query, other.query)
        )
        conflicts = {k for k, _ in left ^ right} & {k for k, _ in left} & {k for k, _ in right}
        return selectors(left) == selectors(right) and not (conflicts - {"ref"})

    def _publisher_page(self, other: Alias) -> bool:
        if (self.path, self.query, self.title) != (other.path, other.query, other.title):
            return False
        if self.path == "/" and self.snippet != other.snippet:
            return False  # Matching home-page titles can introduce different services.
        left, right = publisher(self.host), publisher(other.host)
        if left is None or right is None:
            return False
        if left[1] == right[1]:
            shorter, longer = sorted((left[0], right[0]), key=len)
            return longer.partition(".")[2] == shorter
        if left[0] != right[0]:
            return False
        # A matching SKU at two regional storefronts can carry a different local offer.
        both_regional = all(len(suffix.rsplit(".", 1)[-1]) == 2 for suffix in (left[1], right[1]))
        return not both_regional or self.snippet == other.snippet


def category_file(path: str) -> str | None:
    """A root article or a category wrapper can share a document filename."""
    name = (
        path.removeprefix("/category/") if path.startswith("/category/") else path.removeprefix("/")
    )
    return name if "/" not in name and name.endswith((".htm", ".html")) else None


def dated_category_copy(article: SearchResult, category: SearchResult, filename: str) -> bool:
    """A category can reprint its one article under a different search excerpt.

    The kernel release captures shared the release day, filename, topic and vocabulary.
    Reading both full documents confirmed that only the category's pagination differed.
    """
    topic = filename.partition(".")[0].casefold()
    if not category.title.casefold().endswith((" - " + topic, " | " + topic)):
        return False
    common = (set(tokens(article.title)) & set(tokens(category.title))) - STOP
    if topic not in common or len(common) < 2:
        return False
    excerpts = [set(tokens(r.snippet.partition(" · ")[-1])) - STOP for r in (article, category)]
    shared = {w for w in excerpts[0] & excerpts[1] if len(w) >= 4}
    if not (shared & (common - {topic})) or len(shared - common) < 2:
        return False
    dates = [listing_dates(r)[1] for r in (article, category)]
    return bool(
        dates[0]
        and dates[1]
        and dates[0].period.first == dates[0].period.last
        and dates[0].period == dates[1].period
    )
