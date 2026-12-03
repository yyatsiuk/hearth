"""Words of a query that state a level or a kind of work, and the experience a posting asks.

Run 3 (2026-11-26): "new graduate registered nurse" in Austin gave "10 match (9 close)", nine
of them experienced contract roles ("Minimum of 1 year acute care experience", "Locum tenens
| Contract | Per diem"). A level word must be in a matching posting's title and is never the
word a close match may lack; a kind word (part-time, contract) may be in the title or the
listing's job types; a new-graduate, entry-level or intern query takes no posting that asks for
a year or more of experience.
"""

import re

from hearth.offers.jobs.text import query_words, words

# Folded by text.words: "new grad" and "new graduate" are newgrad.
LEVEL = frozenset(("newgrad", "entry", "intern", "internship", "junior", "senior", "staff"))
LEVEL |= frozenset(("principal", "lead"))
KIND = frozenset(("parttime", "seasonal", "contract", "temporary", "fulltime"))
_STARTING = frozenset(("newgrad", "entry", "intern", "internship"))
_PART_TIME = re.compile(r"\bpart[\s-]+time\b", re.I)
_FULL_TIME = re.compile(r"\bfull[\s-]+time\b", re.I)
_WORD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}
_YEARS = re.compile(
    r"\b(?:(?:minimum|at least)\s+(?:of\s+)?)?(\d{1,2}|one|two|three|four|five|six|seven)\+?"
    r"\s*(?:\(\d+\)\s*)?(?:or more\s+)?years?\b[^.\n]{0,40}?\bexperience\b",
    re.I,
)


def fold(text: str) -> str:
    """Part-time and full-time as one word each, before the shared folding."""
    return _FULL_TIME.sub("fulltime", _PART_TIME.sub("parttime", text))


def asked_levels(query: str) -> tuple[str, ...]:
    return tuple(w for w in query_words(fold(query)) if w in LEVEL)


def asked_kinds(query: str) -> tuple[str, ...]:
    return tuple(w for w in query_words(fold(query)) if w in KIND)


def starting(query: str) -> bool:
    """A query for a first job: new graduate, entry level or intern."""
    return bool(_STARTING.intersection(asked_levels(query)))


def experience_years(text: str) -> int | None:
    """The fewest years of experience the text asks for, or None when it asks none."""
    found = [
        int(n) if n.isdigit() else _WORD[n.casefold()]
        for n in (m[1] for m in _YEARS.finditer(text))
    ]
    return min(found) if found else None


def title_query(query: str) -> str:
    """The query's words a title must hold: kind words are matched on the listing instead."""
    return " ".join(w for w in words(fold(query)) if w not in KIND)


def head_noun(query: str) -> str | None:
    """The query's last word that is neither a level nor a kind: "associate", "engineer"."""
    named = [w for w in query_words(fold(query)) if w not in LEVEL and w not in KIND]
    return named[-1] if named else None


def has_kind(kind: str, texts: list[str]) -> bool:
    return any(kind in words(fold(text)) for text in texts if text)
