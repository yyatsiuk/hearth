"""A column name and a value next to it in the question bind that value to that column.

"RTE 205 CNTY QZ TOT_TRK_AADT" on Caltrans's truck counts asks for the rows whose RTE is 205
and whose CNTY is QZ. Read as loose words it returned six rows of other routes whose
description reads "JCT. RTE. 205", and none of Route 205 (the public truck-count workbook,
2026-11-30).

The value usually follows the name ("Rank 50", "Rank is 50", "Rank: 50"). A column with no
value after it takes the one before it when the question links them: "50 in column Rank",
"50 in the Rank column", "Wheat in column Item". A bare number right before the name
("50 Rank", "48 49 50 Rank", "50th Rank") is only a candidate, bound after a reading
without it found no row.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple

from hearth.text.match_text import compatible

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_ORDINAL = re.compile(r"(\d+)(?:st|nd|rd|th)")
_SPELLED = re.compile(r"(?:(?<!\w)-(?=\d))?\w+(?:[-.'/\u2019]\w+)*")  # table_query's words
# Words of a run, at most: a value is a code or a few words of a name.
_RUN = 6
# "Rank is 50", "Rank equals 50", "Rank is equal to 50": the words between a name and its value.
_LINK_FIRST = frozenset({"is", "are", "was", "were", "equals", "equal"})
_LINK_MORE = frozenset({"equal", "equals", "to"})
# What may stand between a value and the column it belongs to, longest first.
_BEFORE = (("in", "the", "column"), ("in", "column"), ("in", "the"), ("in",))
# A word before a link that is not a value: "what is the production of Wheat in column Item".
_STOP = frozenset(
    re.findall(
        r"\w+",
        "a an and as at by for from in of on or per the to what which where who is are was were "
        "its first last row rows with has have whose value values column",
    )
)


def _number(text: str) -> float | None:
    return float(text) if _NUMBER.fullmatch(text) else None


def _ordinal(word: str) -> float | None:
    match = _ORDINAL.fullmatch(word)
    return float(match[1]) if match else None


@dataclass(frozen=True, slots=True)
class Binding:
    column: int
    name: str  # the column as the question wrote it, for a note
    values: tuple[str, ...]  # alternatives when numeric, else the words of one run
    numeric: bool
    positions: frozenset[int]  # the question's words it consumed, the column's name too

    shown: tuple[str, ...] = ()  # the values as the question wrote them

    @property
    def label(self) -> str:
        return f"{self.name} {' '.join(self.shown or self.values)}".strip()

    def held(self, cell: object, words: tuple[str, ...]) -> tuple[str, ...]:
        """The value words the cell holds; () when it holds none.

        A number equals one asked (RTE 084 is "RTE 84"); a name holds the longest leading
        part of the run whole-word ("Area India Wheat" binds India to Area).
        """
        if cell is None:
            return ()
        if self.numeric:
            number = _number(compatible(str(cell)).strip())
            return tuple(v for v in self.values if number is not None and _number(v) == number)
        joined = f" {' '.join(words)} "
        for size in range(len(self.values), 0, -1):
            if f" {' '.join(self.values[:size])} " in joined:
                return self.values[:size]
        # "50th Rank": an ordinal also counts the plain number a cell holds ("50th Street" above).
        count = _ordinal(self.values[0])
        if count is not None and _number(compatible(str(cell)).strip()) == count:
            return self.values[:1]
        return ()

    def keys(self, held: tuple[str, ...]) -> frozenset[str]:
        """Words a row's key holds for this binding: the values and their column's tags."""
        return frozenset(held) | frozenset(f"{self.column}={value}" for value in held)


def _occurrences(
    names: Sequence[tuple[str, ...]], words: Sequence[str]
) -> list[tuple[int, int, int]]:
    """Where the question names a column: (start, end, column), longest names first."""
    taken = [False] * len(words)
    found = []
    for column in sorted(range(len(names)), key=lambda i: -len(names[i])):
        name = names[column]
        if not name:
            continue
        for start in range(len(words) - len(name) + 1):
            end = start + len(name)
            if tuple(words[start:end]) == name and not any(taken[start:end]):
                found.append((start, end, column))
                taken[start:end] = [True] * len(name)
    return sorted(found)


class _Value(NamedTuple):
    first: int  # position of the value's first word
    last: int  # one past the column's name, or its trailing "column"
    values: tuple[str, ...]
    numeric: bool


def _link(words: Sequence[str], end: int, named: frozenset[int]) -> int:
    """How many words stand between a name and its value: "column", then "is" or "is equal to".

    A link word counts only when a value word follows it; "Rank is" alone keeps "is" as a value.
    """
    at = end + int(end < len(words) and words[end] == "column" and end not in named)
    if at >= len(words) or words[at] not in _LINK_FIRST:
        return at - end
    size = 1
    while size < 3 and at + size < len(words) and words[at + size] in _LINK_MORE:
        size += 1
    after = at + size
    return after - end if after < len(words) and after not in named else at - end


def _forward(words: Sequence[str], end: int, named: frozenset[int]) -> _Value | None:
    """The value after a column's name: the numbers that follow, or the words up to the next
    column name or number, once any link word is skipped."""
    first = end + _link(words, end, named)
    values: list[str] = []
    numeric = False
    for position in range(first, min(first + _RUN, len(words))):
        word = words[position]
        is_number = _NUMBER.fullmatch(word) is not None
        if position in named or (values and is_number != numeric):
            break
        numeric = is_number
        values.append(word)
    return _Value(end, first + len(values), tuple(values), numeric) if values else None


def _link_before(words: Sequence[str], start: int, taken: set[int]) -> tuple[str, ...]:
    for phrase in _BEFORE:
        first = start - len(phrase)
        if (
            first >= 0
            and tuple(words[first:start]) == phrase
            and taken.isdisjoint(range(first, start))
        ):
            return phrase
    return ()


def _numbers_before(words: Sequence[str], cut: int, taken: set[int]) -> list[int]:
    """The bare numbers that end right before `cut`: a run of numbers, or one ordinal."""
    found: list[int] = []
    for position in range(cut - 1, max(-1, cut - 1 - _RUN), -1):
        word = words[position]
        if position in taken:
            break
        if _NUMBER.fullmatch(word):
            found.append(position)
        elif not found and _ordinal(word) is not None:
            return [position]
        else:
            break
    return found[::-1]


def _backward(
    words: Sequence[str], start: int, end: int, taken: set[int]
) -> tuple[_Value, bool] | None:
    """The value before a column's name, and whether a link ("in column") joined them.

    A number binds with any link or none; a word only with an explicit "in ... column", since
    in "India Wheat Production" the words are row words and Production is what is asked.
    """
    tail = int(end < len(words) and words[end] == "column" and end not in taken)
    phrase = _link_before(words, start, taken)
    cut = start - len(phrase)
    found = _numbers_before(words, cut, taken)
    if not found and phrase and ("column" in phrase or tail):
        word = words[cut - 1] if cut else ""
        plain = _NUMBER.fullmatch(word) is None and _ordinal(word) is None
        if cut and cut - 1 not in taken and word not in _STOP and plain:
            found = [cut - 1]
    if not found:
        return None
    values = tuple(words[i] for i in found)
    numeric = _NUMBER.fullmatch(values[0]) is not None
    return _Value(found[0], end + tail, values, numeric), bool(phrase)


def _binding(
    column: int, words: Sequence[str], spelled: dict[str, str], span: tuple[int, int], value: _Value
) -> Binding:
    start, end = span
    return Binding(
        column,
        # A note names a binding as the question wrote it: "CNTY QZ", not "CNTY qz".
        " ".join(spelled.get(word, word) for word in words[start:end]),
        value.values,
        value.numeric,
        frozenset(range(min(start, value.first), max(end, value.last))),
        tuple(spelled.get(word, word) for word in value.values),
    )


def resolve(
    names: Sequence[tuple[str, ...]],
    words: Sequence[str],
    dropped: frozenset[str] = frozenset(),
    source: str = "",
    *,
    question: bool = False,
) -> tuple[tuple[Binding, ...], tuple[Binding, ...]]:
    """The question's bindings, and the candidates held back until a reading without them
    found no row.

    Values after a name come first and keep their words ("Rank 50 51 52", "Rank is 50"). A
    column with no value after it, or whose value was in `dropped` (held by no row, so read
    as ordinary words), takes the one before it: bound at once when a link joins them ("50 in
    column Rank"), held back as a candidate when it is a bare number ("50 Rank"). A word is
    taken by one binding only.
    """
    spans = _occurrences(names, words)
    spelled = {w.casefold(): w for w in reversed(_SPELLED.findall(source))}
    named = frozenset(i for start, end, _ in spans for i in range(start, end))
    taken = set(named)
    bound: list[Binding] = []
    bare: list[tuple[int, int, int]] = []
    for start, end, column in spans:
        # In "mag for the first reviewed quake", "for" introduces the row
        # selector. Do not bind that selector to the requested measure.
        if question and end < len(words) and words[end] == "for" and spelled.get("for") == "for":
            continue
        value = _forward(words, end, named)
        binding = _binding(column, words, spelled, (start, end), value) if value else None
        if binding is None or binding.label in dropped:
            bare.append((start, end, column))
            continue
        bound.append(binding)
        taken.update(binding.positions)
    candidates: list[Binding] = []
    for start, end, column in bare:
        if (found := _backward(words, start, end, taken)) is None:
            continue
        binding = _binding(column, words, spelled, (start, end), found[0])
        if binding.label in dropped:
            continue
        taken.update(binding.positions)
        (bound if found[1] else candidates).append(binding)
    return tuple(bound), tuple(candidates)
