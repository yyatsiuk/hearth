"""Recognize editions by their document path and title, independently of the publisher."""

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

_VERSION = re.compile(r"v?(?:0|[1-9]\d{0,2})(?:\.\d{1,4}){0,3}|stable|latest|current", re.I)
_DOCUMENT_DIR = frozenset({"api", "doc", "docs", "documentation", "version", "versions", "javase"})
_IDENTIFIER_DIR = frozenset(
    {
        "article",
        "articles",
        "id",
        "issue",
        "issues",
        "news",
        "page",
        "pages",
        "posts",
        "archive",
        "archives",
    }
)
_LANGUAGE = re.compile(r"[a-z]{2}(?:-[a-zA-Z]{2})?")
# Javadoc added a module directory in Java 9. Match the package/class under docs/api,
# the class in the heading and the Javadoc edition label before ignoring that layout.
_JAVADOC = re.compile(
    r"/(?:en/java/)?javase/(\d{1,3})/docs/api/(?:(?:[\w]+\.)+[\w]+/)?([\w/]+\.html)$"
)
_JAVA_TITLE = re.compile(
    r"^([\w.]+)\s*\(Java (?:Platform )?SE\s+(\d+)(?:\s*&\s*JDK\s+\2)?\s*\)(?:\s*[-|].*)?$", re.I
)
# Explicit edition tags and decimals are unambiguous. A bare major also occurs in
# "top 8" or "8 examples", where it does not request the eighth edition.
_QUERY_VERSION = re.compile(
    r"(?<![\w.])(?P<prefix>v|jdk\s*)?(?P<value>\d{1,3}(?:\.\d+){0,3}|stable|latest|current)(?![\w.]|\.\d)",
    re.I,
)
_COUNT_BEFORE = re.compile(r"\b(?:top|first|last|page|step|limit)\s*$", re.I)
_COUNT_AFTER = re.compile(r"^\s+(?:examples?|results?|items?|steps?|ways?)\b", re.I)


def _named_versions(query: str) -> set[str]:
    named = set()
    for match in _QUERY_VERSION.finditer(query):
        value = match["value"].lower()
        if (
            value.isdecimal()
            and not match["prefix"]
            and (
                _COUNT_BEFORE.search(query[: match.start()])
                or _COUNT_AFTER.match(query[match.end() :])
            )
        ):
            continue
        named.add(value)
    return named


@dataclass(frozen=True)
class Edition:
    url: str
    version: str
    explicit: bool
    module: str = ""


def _document(url: str, title: str) -> tuple[tuple[str, str, str, str], Edition] | None:
    if not title.strip():
        return None
    parts = urlsplit(url)
    if java := _JAVADOC.fullmatch(parts.path):
        heading = _JAVA_TITLE.fullmatch(title.strip())
        if heading and heading[2] == java[1] and java[2].endswith("/" + heading[1] + ".html"):
            return (
                (parts.netloc, "/javase/{version}/docs/api/" + java[2], parts.query, heading[1]),
                Edition(
                    url,
                    java[1],
                    True,
                    parts.path.partition("/docs/api/")[2].removesuffix(java[2]).rstrip("/"),
                ),
            )
    return _edition_path(parts.netloc, parts.path, parts.query, title, url)


def _edition_path(
    host: str, address: str, query: str, title: str, url: str
) -> tuple[tuple[str, str, str, str], Edition] | None:
    path = address.split("/")
    indices = [i for i, segment in enumerate(path) if _VERSION.fullmatch(segment)]
    if len(indices) != 1:
        return None
    i = indices[0]
    segment = path[i].lower()
    if any(p.lower() in _IDENTIFIER_DIR for p in path[:i]):
        return None
    prior = path[i - 1].lower()
    documentation = any(p.lower() in _DOCUMENT_DIR for p in path[:i])
    locale = bool(_LANGUAGE.fullmatch(prior))
    explicit = (
        documentation or segment.startswith("v") or segment in {"stable", "latest", "current"}
    )
    if not explicit:
        # A decimal may be an invoice or record ID. Roots and language directories
        # can carry an edition; an arbitrary numeric hierarchy cannot establish one.
        if i != 1 and not locale and not host.startswith("docs."):
            return None
        explicit = "." in segment
    # Release notes or package records indexed *by* release are distinct documents.
    # A version directory needs a common document below it, or an explicit docs root.
    if (
        not any(path[i + 1 :])
        and prior not in _DOCUMENT_DIR
        and not (i == 1 and segment.startswith("v"))
    ):
        return None
    path[i] = "{version}"
    key = (host, "/".join(path), query, " ".join(title.casefold().split()))
    return key, Edition(url, segment.removeprefix("v"), explicit)


def _preference(item: Edition, named: set[str]) -> tuple[bool, bool, int, tuple[int, ...]]:
    value = item.version
    numbers = tuple(map(int, value.split("."))) if value[0].isdigit() else ()
    # With no named version, prefer the publisher's stable release channel when
    # both stable and a potentially pre-release latest are listed.
    channel = {"latest": 1, "current": 2, "stable": 3}.get(value, 0)
    return (value in named, any(value.startswith(v + ".") for v in named), channel, numbers)


def families(rows: Iterable[tuple[str, str]], query: str) -> Iterator[tuple[str, list[str]]]:
    groups: dict[tuple[str, str, str, str], list[Edition]] = defaultdict(list)
    for url, title in rows:
        if found := _document(url, title):
            key, item = found
            groups[key].append(item)
    named = _named_versions(query)
    for editions in groups.values():
        if len({e.module for e in editions if e.module}) > 1:
            continue  # Identical package/class names can belong to different modules.
        majors = {e.version.partition(".")[0] for e in editions if e.explicit}
        members = [e for e in editions if e.explicit or e.version in majors]
        if len({e.version for e in members}) > 1:
            chosen = max(members, key=lambda e: _preference(e, named))
            yield chosen.url, [e.url for e in members]
