"""Recognize a publisher and its reference page from the query and search listings."""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from hearth.changes.target import parse_target
from hearth.search.features import PageText
from hearth.search.fusion import EngineList, FusedResult
from hearth.search.page_alias import bare_host, publisher_parts
from hearth.search.parsing import RawResult, on_site, site_content_words, site_filter
from hearth.search.words import STOP, fold, script_words
from hearth.temporal import without_index_dateline

_SWITCH = re.compile(r"(?<![\w-])--[a-z][\w-]*", re.I)
_CODE = re.compile(r"\b[a-z]+[0-9]{2,}\b", re.I)
_REFERENCE = {"doc", "docs", "documentation", "faq", "reference", "manual", "man", "spec"}
_FILL = STOP | _REFERENCE | {"option", "options", "source", "error", "official"}
_ADDRESS = re.compile(
    r"(?<![\w.@-])(?:https?://|www\.|(?=(?:docs?|manual)\.))(?:[a-z0-9-]+\.)+[a-z]{2,63}(?![\w.@:-])",
    re.I,
)
_PROJECT_LINK = re.compile(r"\b(?:documentation|homepage|project website)\s*[:=-]\s*$", re.I)


def _words(text: str) -> set[str]:
    return set(script_words(fold(text))) - _FILL


def _publisher(host: str) -> str:
    parts = publisher_parts(bare_host(host))
    return parts[0].rsplit(".", 1)[-1] if parts else ""


def _address(match: re.Match[str]) -> str:
    return bare_host(match.group().lower().split("://")[-1])


def _project_matches(url: str, terms: set[str]) -> bool:
    try:
        target = parse_target(url)
    except ValueError:
        return False
    path = unquote(urlsplit(url).path).strip("/")
    name = target.name.lower()
    if target.ecosystem == "github":
        owner, repo = name.split("/")
        return path.lower() == name and repo in terms and (owner == repo or owner in terms)
    return path.split("/", 1)[-1].lower() == name and name.split("/")[-1] in terms


def _references(row: RawResult, terms: set[str]) -> tuple[set[str], set[str]]:
    """Cited names that match the subject, plus explicitly labelled registry links."""
    cited, resolved = set(), set()
    text = row.title + " " + row.content
    for match in _ADDRESS.finditer(text):
        host = _address(match)
        if on_site(row.url, host):
            continue
        if _publisher(host) in terms:
            cited.add(host)
        if _PROJECT_LINK.search(text[: match.start()]) and _project_matches(row.url, terms):
            resolved.add(host)
    return cited, resolved


@dataclass(frozen=True)
class SubjectSite:
    host: str | None = None
    missing: bool = False


def resolve_site(query: str, lists: Sequence[EngineList]) -> SubjectSite:
    """Use a named address, a package's docs link, or two publishers citing the same host."""
    terms = _words(query)
    named = {_address(m) for m in _ADDRESS.finditer(query)}
    resolved: set[str] = set()
    cited: dict[str, set[tuple[str, str]]] = defaultdict(set)
    returned = set()
    for group in lists:
        for row in group.results:
            if row.engines and group.engine not in row.engines:
                continue
            try:
                host = bare_host(urlsplit(row.url).hostname or "")
            except ValueError:
                continue
            parts = publisher_parts(host)
            if not parts:
                continue
            returned.add(host)
            if not named:
                links, addresses = _references(row, terms)
                resolved.update(addresses)
                for destination in links:
                    cited[destination].add((parts[0].rsplit(".", 1)[-1], parts[1]))
    candidates = (
        named or resolved or {host for host, publishers in cited.items() if len(publishers) >= 2}
    )
    if len(candidates) != 1 or not lists:
        return SubjectSite()
    target = next(iter(candidates))
    return SubjectSite(target, not any(h == target or h.endswith("." + target) for h in returned))


@dataclass(frozen=True)
class _Request:
    terms: set[str]
    switches: set[str]
    codes: set[str]
    acronyms: set[str]
    publishers: dict[str, set[str]]
    source: bool

    def answers(self, item: FusedResult, scoped: bool) -> bool:
        result = item.result
        parts = urlsplit(result.url)
        host = bare_host(parts.hostname or "")
        publisher = _publisher(host)
        path = unquote(parts.path).casefold().strip("/").split("/")
        name = path[-1].rsplit(".", 1)[0]
        docs_host = host.partition(".")[0] in _REFERENCE
        reference = docs_host or bool(_REFERENCE.intersection(path[:-1]))
        topic = self.terms - {publisher}
        title = _words(result.title)
        text = result.title + " " + result.snippet
        words = title | _words(result.snippet)
        if self.codes and name in self.codes and name in title and docs_host:
            # A code need not spell out the product. Other listings naming the
            # publisher and matching diagnostic words disambiguate its index entry.
            return bool(
                any(
                    word in self.terms or self.publishers.get(word, set()) - {publisher}
                    for word in _words(publisher)
                )
                and (topic - self.codes) & words
            )
        if not (scoped or publisher in self.terms):
            return False
        # A source directory matching the question or a named acronym's own entry
        # is more specific than the same words anywhere in a long article slug.
        source = self.source and "src" in path and "." in path[-1] and topic.intersection(path[:-1])
        named_file = (
            name in self.acronyms & topic
            and name in words
            and bool((topic - {name}) & (words | _words(" ".join(item.other_snippets))))
        )
        if source or named_file:
            return True
        if not reference:
            return False
        if self.switches:
            return self.switches <= set(_SWITCH.findall(text.lower()))
        # Plain documentation needs independent topic words. A partial match in a
        # longer question needs almost the whole question in the description.
        return len(topic) >= 2 and (
            (topic <= words and len(title & topic) >= 2)
            or (scoped and len(topic) >= 5 and len(topic - words) <= 1)
        )


def prefer_reference(
    query: str, ordered: tuple[FusedResult, ...], pages: Mapping[str, PageText], site: str | None
) -> tuple[FusedResult, ...]:
    """Promote an answering reference over commentary. Keep the current manual's edition."""
    if not ordered:
        return ordered
    scope = site_filter(query)
    terms = (
        set(site_content_words(query)) - _FILL if scope.active else _words(_ADDRESS.sub(" ", query))
    )
    codes = set(_CODE.findall(query.lower()))
    publishers: dict[str, set[str]] = defaultdict(set)
    if codes:
        for item in ordered:
            publisher = _publisher(urlsplit(item.result.url).hostname or "")
            for word in _words(item.result.title):
                publishers[word].add(publisher)
    request = _Request(
        terms,
        set(_SWITCH.findall(query.lower())),
        codes,
        {word.lower() for word in script_words(query) if len(word) >= 2 and word.isupper()},
        publishers,
        "source" in query.lower().split(),
    )
    chosen = []
    seen_entries: set[tuple[str, str]] = set()
    for item in ordered:
        url = item.result.url
        page = pages.get(url)
        if page is not None and not page.readable:
            continue
        # A mirror can use the project name as its domain. The same passage at the
        # same manual path provides no reason to move it above the earlier copy.
        entry = urlsplit(url).path, without_index_dateline(item.result.snippet)
        if entry[1] and entry in seen_entries:
            continue
        seen_entries.add(entry)
        scoped = (scope.active and scope.allows(url)) or bool(site and on_site(url, site))
        if request.answers(item, scoped):
            if item is ordered[0]:
                return ordered
            chosen.append(item)
            if not request.source or len(chosen) == 2:
                break
    if not chosen:
        return ordered
    first = ordered[0].result
    top = urlsplit(first.url)
    candidate = urlsplit(chosen[0].result.url)
    if (
        bare_host(top.hostname or "") == bare_host(candidate.hostname or "")
        and (
            _REFERENCE.intersection(top.path.lower().split("/"))
            or top.netloc.partition(".")[0] in _REFERENCE
        )
        and (terms - {_publisher(top.hostname or "")}) & _words(first.title)
    ):
        return ordered
    return (*chosen, *(item for item in ordered if item not in chosen))
