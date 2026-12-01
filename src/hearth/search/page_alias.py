"""Evidence from two search listings for an alternate address; no page reads."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl

from hearth.models import SearchResult

_NUMBERS = re.compile(r"\d+")


def bare_host(host: str) -> str:
    """Remove www only from a DNS name with a publisher label and a suffix."""
    bare = host.removeprefix("www.")
    return bare if "." in bare and not bare.rsplit(".", 1)[-1].isdigit() else host


def _publisher_parts(host: str) -> tuple[str, str] | None:
    """Split an already www-stripped host by its shape, identically on every machine."""
    labels = host.split(".")
    if len(labels) < 2 or not all(labels) or ":" in host or labels[-1].isdigit():
        return None
    last = labels[-1]
    # A short label before a two-letter country code can be part of the suffix.
    compound = (
        len(labels) > 2
        and len(last) == 2
        and last.isalpha()
        and len(labels[-2]) <= 3
        and labels[-2].isalpha()
    )
    boundary = -2 if compound else -1
    return ".".join(labels[:boundary]), ".".join(labels[boundary:])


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
            bare_host(host),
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
        if (self.path, self.query, self.title) != (other.path, other.query, other.title) or (
            self.path == "/" and self.snippet != other.snippet
        ):
            return False  # Matching home-page titles can introduce different services.
        left, right = _publisher_parts(self.host), _publisher_parts(other.host)
        if left is None or right is None:
            return False
        if left[1] == right[1]:
            shorter, longer = sorted((left[0], right[0]), key=len)
            # A child of a bare domain can be an independent tenant. Require the
            # same nonempty excerpt before connecting that child to its parent.
            return longer.partition(".")[2] == shorter and (
                "." in shorter or bool(self.snippet and self.snippet == other.snippet)
            )
        if left[0] != right[0]:
            return False
        # For a subdomain, two single-label suffixes leave a tenant and its host
        # indistinguishable across registries (user.example.io / user.example.com).
        if "." in left[0] and "." not in left[1] and "." not in right[1]:
            return False
        # A matching SKU at two regional storefronts can carry a different local offer.
        both_regional = all(len(suffix.rsplit(".", 1)[-1]) == 2 for suffix in (left[1], right[1]))
        return not both_regional or self.snippet == other.snippet
