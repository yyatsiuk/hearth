"""A question's words matched against JSON field names and values."""

import re
from dataclasses import dataclass

from hearth.answers.data.dates import key_words
from hearth.text.match_text import compatible

# British and American spellings of one field: "licence" asked of Crossref's `license`
# (2026-11-26 real-task run). Applied to both sides, so a collision needs two real words.
_VARIANTS = (
    (re.compile(r"(?<=\w{3})ence$"), "ense"),
    (re.compile(r"(?<=\w{2})our$"), "or"),
    (re.compile(r"(?<=\w{2})tre$"), "ter"),
    (re.compile(r"(?<=\w{3})is(e|ation|ed|ing)$"), r"iz\1"),
)


def singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is", "ics")):
        return word[:-1]
    return word


def term(word: str) -> str:
    word = singular(word.casefold())
    for pattern, replacement in _VARIANTS:
        word = pattern.sub(replacement, word)
    return word


def terms(text: str) -> frozenset[str]:
    return frozenset(term(word) for word in key_words(text))


@dataclass(frozen=True, slots=True)
class Ask:
    """The question as matchable terms, in the order it names them."""

    order: tuple[str, ...]
    names: frozenset[str]

    @classmethod
    def of(cls, words: frozenset[str], names: frozenset[str], query: str) -> "Ask":
        wanted = {term(word) for word in words}
        spoken = [term(word) for word in key_words(query)]
        order = tuple(dict.fromkeys(w for w in spoken if w in wanted))
        return cls(order + tuple(sorted(wanted - set(order))), names)

    @property
    def words(self) -> frozenset[str]:
        return frozenset(self.order)

    def position(self, matched: frozenset[str]) -> int:
        return min((self.order.index(w) for w in matched if w in self.order), default=99)


@dataclass(frozen=True, slots=True)
class Hit:
    """How one field matches: every word of its own name, part of its path, or its value."""

    full: frozenset[str] = frozenset()
    partial: frozenset[str] = frozenset()
    value: frozenset[str] = frozenset()

    @property
    def words(self) -> frozenset[str]:
        return self.full | self.partial | self.value


def field_hit(path: tuple[str, ...], text: str, ask: Ask) -> Hit:
    keys = [key.removeprefix("@") for key in path if key not in {"value", "#text"}]
    own = terms(keys[-1]) if keys else frozenset()
    named = bool(keys) and compatible(keys[-1]).casefold() in ask.names
    full = own if own and (own <= ask.words or named) else frozenset()
    partial = terms(" ".join(keys)) & ask.words
    # A long description mentions many words; only short values can identify a record.
    value = terms(text) & ask.words if len(text) <= 300 and "://" not in text else frozenset()
    return Hit(full, partial - full, value)


def chosen(hits: dict[str, Hit]) -> dict[str, Hit]:
    """Fields the question asks for: a partial name or value match only for an uncovered word.

    "grade inspection date" names grade, grade_date and inspection_date in full; the "date"
    of record_date and the "inspection" of an inspection_type value add nothing.
    """
    covered = frozenset().union(*(hit.full for hit in hits.values()))
    keyed = covered | frozenset().union(*(hit.partial - covered for hit in hits.values()))
    return {
        label: hit
        for label, hit in hits.items()
        if hit.full or hit.partial - covered or hit.value - keyed
    }
