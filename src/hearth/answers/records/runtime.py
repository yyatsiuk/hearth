"""A language's, runtime's or platform's own release data, for a question asking its version.

docs/DESIGN.md section 10, Publisher records named by the question. The record fires only
when the question asks for a version, a release or a release date of a project it names:
the name stands next to a version word ("Go 1.23 release date", "Node LTS", "PostgreSQL
version", "when was Ruby 3.4 released"), right after "latest", "current" or "newest"
("latest stable Rust", "current Node.js"), or in a list after "version(s) of" or "release
dates of". "python list sort stable", "go to the latest news" and "node of Ranvier" name no
release. The data files and their reading are in `runtime_releases.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from hearth.answers.records.publisher_record import Record
from hearth.changes.runtime_releases import SPECS

_TOKEN = re.compile(r"node\.js|v?\d+(?:\.\d+){0,2}|[A-Za-z][A-Za-z0-9+#]*|[?.!,;:()/]", re.I)
_NAMES = {
    "python": "python",
    "cpython": "python",
    "node.js": "node",
    "nodejs": "node",
    "node": "node",
    "golang": "go",
    "go": "go",
    "rust": "rust",
    "postgresql": "postgresql",
    "postgres": "postgresql",
    "kubernetes": "kubernetes",
    "k8s": "kubernetes",
    "php": "php",
    "ruby": "ruby",
}
_STRONG = frozenset({"latest", "current", "newest", "recent"})
_QUALIFIERS = _STRONG | {"stable", "minor", "patch", "point", "most"}
_NOUNS = frozenset({"version", "versions", "release", "releases", "lts"})
# What may follow a version word for it to mean the release: "release date", "LTS version
# is", "version?"; not "release notes", "version manager", "release announcement" (panel
# developer-postgres-io) or "versions Django supports".
_AFTER_NOUN = frozenset({
    "and", "or", ",", "(", ")", "date", "dates", "of", "for", "is", "was", "are", "were",
    "number", "numbers", "today", "now", "currently", "available", "out", "released", "line",
    "lines", "right", "in", "on", "as",
})  # fmt: skip
_END = frozenset("?.!;:")
_TAIL = frozenset({"today", "now", "currently", "available", "out", "right"})
_LIST = frozenset({",", "and", "or", "/", "(", ")", "lts", "line", "lines", "the"})
# "node" alone is also a graph's, a cluster's or a nerve's node.
_NOT_NODE = frozenset({
    "kubernetes", "k8s", "kubectl", "kubelet", "cluster", "clusters", "graph", "graphs", "tree",
    "trees", "linked", "dom", "xml", "html", "neural", "network", "blockchain", "ranvier",
    "lymph", "pool", "pools",
})  # fmt: skip


@dataclass(frozen=True, slots=True)
class Asked:
    key: str
    line: str = ""  # a line ("3.13") or an exact version ("3.13.1") the question names
    lts: bool = False


def _tokens(question: str) -> list[str]:
    return [t.casefold() for t in _TOKEN.findall(question)]


def _version_token(token: str) -> bool:
    return bool(re.fullmatch(r"v?\d+(?:\.\d+){0,2}", token))


def _line(key: str, token: str) -> str:
    """A line the question names; a bare major ("Python 3") names no line."""
    numbers = re.findall(r"\d+", token)
    return ".".join(numbers) if len(numbers) >= SPECS[key].line_parts else ""


def _after(tokens: list[str], start: int) -> tuple[str | None, str | None, bool]:
    """The first word after the name, its line and its qualifiers; the word after it; and
    whether a strong qualifier ("latest") was among those skipped."""
    at, strong = start, False
    while at < len(tokens) and tokens[at] in _QUALIFIERS:
        strong = strong or tokens[at] in _STRONG
        at += 1
    word = tokens[at] if at < len(tokens) else None
    return word, tokens[at + 1] if at + 1 < len(tokens) else None, strong


def _adjacent(tokens: list[str], at: int, line: bool) -> bool:
    word, following, skipped_strong = _after(tokens, at + 1 + line)
    if word == "released" or (word in _NOUNS and _means_release(following)):
        return True
    previous = tokens[at - 1] if at >= 1 else ""
    earlier = tokens[at - 2] if at >= 2 else ""
    # "stable" alone is not enough: "is sort stable python" asks no release.
    strong = previous in _STRONG or (previous == "stable" and earlier in _STRONG)
    ends = word is None or word in _END or word in _TAIL
    return ends and (strong or skipped_strong)


def _means_release(following: str | None) -> bool:
    if following is None or following in _END | _NOUNS | _AFTER_NOUN:
        return True
    return _version_token(following)


def _current_qualifier(words: list[str]) -> bool:
    """A qualifier must touch this release phrase, never a neighbouring project's name."""
    for word in words:
        if word in _STRONG:
            return True
        if word not in _QUALIFIERS | _NOUNS | {"is", "are", "the", "date", "dates", "of", "for"}:
            break
    return False


def _listed(tokens: list[str], *, current_only: bool = False) -> set[int]:
    """The names in a list after "version(s) of", "release dates of" or "releases for"."""
    found: set[int] = set()
    for at, token in enumerate(tokens[1:], start=1):
        if token not in {"of", "for"} or tokens[at - 1] not in _NOUNS | {"date", "dates"}:
            continue
        if current_only:
            prefix = tokens[:at]
            # A single qualifier can govern "current versions and release dates of ...".
            if prefix[-3:] == ["and", "release", "dates"]:
                prefix = prefix[:-3]
            if not _current_qualifier(prefix[::-1]):
                continue
        names = []
        for k in range(at + 1, len(tokens)):
            word = tokens[k]
            if word in _NAMES:
                names.append(k)
            elif word in _END or word in _TAIL:
                break
            elif word not in _LIST and not _version_token(word):
                names = []
                break
        found.update(names)
    return found


def asked(question: str, *, current_only: bool = False) -> tuple[Asked, ...]:
    """The projects whose release the question asks for, in the question's order."""
    tokens = _tokens(question)
    words = set(tokens)
    listed = _listed(tokens, current_only=current_only)
    out: dict[str, Asked] = {}
    for at, word in enumerate(tokens):
        key = _NAMES.get(word)
        if key is None or key in out:
            continue
        if (word == "node" and words & _NOT_NODE) or (key == "ruby" and "rails" in words):
            continue
        nxt = tokens[at + 1] if at + 1 < len(tokens) else ""
        line = _line(key, nxt) if _version_token(nxt) else ""
        adjacent = _adjacent(tokens, at, _version_token(nxt))
        if current_only and adjacent:
            after = at + 1 + int(_version_token(nxt))
            adjacent = _current_qualifier(tokens[:at][::-1]) or _current_qualifier(tokens[after:])
        if at in listed or adjacent:
            out[key] = Asked(key, line, "lts" in words)
    return tuple(out.values())


def title(key: str) -> str:
    return f"{SPECS[key].label}'s own release data"


def runtime(question: str, _today: date) -> tuple[Record, ...]:
    """The release data of each project the question asks the version of; nothing otherwise."""
    return tuple(Record(SPECS[a.key].data, title(a.key)) for a in asked(question))


def runtime_name(text: str) -> str | None:
    """`changes python`: the project a bare name means, or None."""
    return _NAMES.get(text.strip().casefold())
