"""Whose value a cited figure is when a question names several subjects (docs/DESIGN.md
section 10).

Finance task F2 (2026-11-26) asked for four companies' earnings dates in one question; the
reply printed "Sources differ" over Salesforce's, Marvell's and Veeva's dates, each correct
for its own company. A disagreement is between sources about the same subject.

The subjects are the capitalised names in the question. A citation is about the names its
quote, its source's title or its host spell. When every citation that names any of them
shares one name, the question has one subject (a "Luna ferry", the "New York Times") and
nothing changes. Otherwise each citation that names exactly one subject is compared only
with the others about that subject; a citation that names none or several is left out,
since its value cannot be given to one subject.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

_NAME = re.compile(r"(?<![\w&'-])[A-Z][A-Za-z0-9&'-]*[A-Za-z0-9]")
# Capitalised words that are not subjects: question words, calendar words, fiscal labels.
# fmt: off
_COMMON = frozenset({
    "what", "when", "which", "who", "whom", "whose", "where", "why", "how", "is", "are",
    "was", "were", "do", "does", "did", "can", "will", "should", "the", "a", "an", "in",
    "on", "at", "of", "for", "to", "and", "or", "vs", "find", "list", "show", "give",
    "tell", "please", "i", "my", "latest", "current", "next", "today", "fiscal", "quarter",
    "fy", "inc", "corp", "co", "ltd", "llc", "plc", "january", "february", "march", "april",
    "may", "june", "july", "august", "september", "october", "november", "december", "jan",
    "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "monday",
    "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "q1", "q2", "q3",
    "q4", "h1", "h2",
})
# fmt: on


@dataclass(frozen=True, slots=True)
class Witness:
    """What a reply knows about one cited source."""

    about: str = ""  # its title and address
    date: str = ""  # the page's own date
    own: bool = False  # the publishing body's own page or record
    work: int | None = None


class Cited(Protocol):
    @property
    def index(self) -> int: ...
    @property
    def host(self) -> str: ...
    @property
    def context(self) -> str: ...


def names(question: str) -> tuple[str, ...]:
    """The capitalised names a question writes, each once.

    A capitalised first word counts only when another name follows it at once
    ("Salesforce Marvell ..."); alone it is the sentence's start ("Maximum weight ...").
    """
    found = [m for m in _NAME.finditer(question) if m[0].casefold() not in _COMMON]
    start = len(question) - len(question.lstrip())
    kept = []
    for i, m in enumerate(found):
        if m.start() == start and not m[0].isupper():
            following = found[i + 1] if i + 1 < len(found) else None
            if not following or question[m.end() : following.start()].strip():
                continue
        kept.append(m[0])
    return tuple(dict.fromkeys(kept))


def _mentions(name: str, text: str, host: str) -> bool:
    if name.casefold() in re.split(r"[.-]", host.casefold()):
        return True
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None


def by_subject[T: Cited](
    claims: Sequence[T], question: str, witnesses: Mapping[int, Witness]
) -> dict[str, list[T]] | None:
    """Citations grouped by the one subject each names; None when the question has one."""
    subjects = names(question)
    if len(subjects) < 2:
        return None
    marks = []
    for claim in claims:
        about = witnesses[claim.index].about if claim.index in witnesses else ""
        text = f"{claim.context} {about}"
        marks.append(frozenset(n for n in subjects if _mentions(n, text, claim.host)))
    present = [mark for mark in marks if mark]
    if not present or frozenset.intersection(*present):
        return None
    groups: dict[str, list[T]] = defaultdict(list)
    for claim, mark in zip(claims, marks, strict=True):
        if len(mark) == 1:
            groups[next(iter(mark))].append(claim)
    return dict(groups)
