"""A version and its release date belong to one release, even in a catalog of dates."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from hearth.answers.evidence.subjects import names
from hearth.search.words import tokens

_VERSION = re.compile(r"\bv?(\d+(?:\.\d+)+(?:[-.]?(?:a|b|rc|p)\d+)?)\b", re.I)
_CURRENT = re.compile(r"\b(?:latest|newest|current)\b", re.I)
_SERIES = re.compile(r"\b(?:latest|newest|current)\s+(major|minor|patch|beta|preview)\b", re.I)
_HISTORICAL = re.compile(r"\b(?:superseded|historical|previous|archived|unreleased)\b", re.I)


def _versions(text: str) -> set[str]:
    return {m[1].casefold() for m in _VERSION.finditer(text)}


def requested_release(question: str) -> str:
    versions = _versions(question)
    if len(versions) == 1:
        return versions.pop()
    return "latest" if _CURRENT.search(question) else ""


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    current: bool


def _release(line: str, question: str, *, latest: bool) -> Release | None:
    versions = _versions(line)
    if len(versions) > 1 or (latest and _HISTORICAL.search(line)):
        return None
    # "Latest major version" and "latest release" describe different series.
    if (m := _SERIES.search(line)) and m[1].casefold() not in question.casefold().split():
        return None
    current = bool(_CURRENT.search(line)) and not re.search(
        r"\b(?:releases|versions|editions)\b", line, re.I
    )
    return Release(next(iter(versions), ""), current)


_SCAFFOLD = {
    "latest",
    "newest",
    "current",
    "stable",
    "major",
    "minor",
    "patch",
    "version",
    "release",
    "date",
    "released",
    "publication",
    "published",
    "day",
    "its",
    "was",
    "which",
    "what",
    "please",
    "me",
    "tell",
}


def dated_passages(
    text: str, question: str, requested: str, title: str
) -> Iterator[tuple[Release, str]]:
    """A date may inherit a release heading. A different explicit version resets its scope."""
    asked = (
        set(tokens(" ".join(names(question))))
        or set(tokens(_VERSION.sub("", question))) - _SCAFFOLD
    )
    headings: list[tuple[int, Release | None, set[str]]] = [
        (0, _release(title, question, latest=requested == "latest"), set(tokens(title)))
    ]
    label = ""
    for raw in text.splitlines():
        line = raw.strip().replace("**", "")
        if not line:
            continue
        if m := re.match(r"^(#{1,6})\s+", line):
            level = len(m[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append(
                (level, _release(line, question, latest=requested == "latest"), set(tokens(line)))
            )
        # An explicit prior version beside a date overrides the enclosing release heading.
        scope = _release(line, question, latest=requested == "latest")
        about = set(tokens(line))
        for _, parent, subject in reversed(headings):
            about.update(subject)
            if scope is None or parent is None:
                scope = None
                break
            if scope.version and parent.version and scope.version != parent.version:
                break
            scope = Release(scope.version or parent.version, scope.current or parent.current)
        if (
            scope is not None
            and asked <= about
            and (scope.version or scope.current)
            and requested in ("latest", scope.version)
        ):
            yield scope, f"{label} {line}" if label else line
        label = line if re.fullmatch(r"(?:release|publication) date[: ]*", line, re.I) else ""


class Dated(Protocol):
    @property
    def index(self) -> int: ...
    @property
    def value(self) -> str: ...
    @property
    def release(self) -> Release | None: ...


def unambiguous[T: Dated](claims: Sequence[T]) -> list[T]:
    """Several dates with the same scope on one page are a list, not a single answer."""
    values: dict[tuple[int, str], set[str]] = {}
    for c in claims:
        if c.release:
            values.setdefault((c.index, c.release.version), set()).add(c.value)
    current: dict[int, set[str]] = {}
    for claim in claims:
        if claim.release and claim.release.current and claim.release.version:
            current.setdefault(claim.index, set()).add(claim.release.version)
    return [
        c
        for c in claims
        if c.release
        and len(values[c.index, c.release.version]) == 1
        and len(current.get(c.index, ())) <= 1
    ]


def same_release[T: Dated](claims: Sequence[T], requested: str) -> list[list[T]]:
    """Two dates can conflict only for the same edition the question asks about."""
    if not requested:
        return [list(claims)]
    editions: dict[str, list[T]] = {}
    current = set()
    for claim in claims:
        if scope := claim.release:
            editions.setdefault(scope.version, []).append(claim)
            if scope.current:
                current.add(scope.version)
    if requested != "latest":
        return [editions.get(requested, [])]
    # A plain "current release date" can corroborate one unambiguously named latest release.
    named = current - {""}
    if len(named) == 1 and "" in editions:
        editions[next(iter(named))].extend(editions.pop(""))
    return [group for edition, group in editions.items() if edition in current]
