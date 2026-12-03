"""A column name followed by a value in the question binds that value to that column.

"RTE 205 CNTY QZ TOT_TRK_AADT" on Caltrans's truck counts asks for the rows whose RTE is 205
and whose CNTY is QZ. Read as loose words it returned six rows of other routes whose
description reads "JCT. RTE. 205", and none of Route 205 (the public truck-count workbook,
2026-11-30).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from hearth.text.match_text import compatible

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_SPELLED = re.compile(r"(?:(?<!\w)-(?=\d))?\w+(?:[-.'/\u2019]\w+)*")  # table_query's words
# Words of a run, at most: a value is a code or a few words of a name.
_RUN = 6


def _number(text: str) -> float | None:
    return float(text) if _NUMBER.fullmatch(text) else None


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


def bindings(
    names: Sequence[tuple[str, ...]],
    words: Sequence[str],
    dropped: frozenset[str] = frozenset(),
    source: str = "",
    *,
    question: bool = False,
) -> tuple[Binding, ...]:
    """Each column the question names with a value right after it.

    The value is the numbers that follow (alternatives: "Year 2000 2010 2020"), or the
    words up to the next column name or number. A binding in `dropped` was held by no row,
    so its words are read as ordinary words.
    """
    spans = _occurrences(names, words)
    # A note names a binding as the question wrote it: "CNTY QZ", not "CNTY qz".
    spelled = {w.casefold(): w for w in reversed(_SPELLED.findall(source))}
    named = {i for start, end, _ in spans for i in range(start, end)}
    found = []
    for start, end, column in spans:
        # In "mag for the first reviewed quake", "for" introduces the row
        # selector. Do not bind that selector to the requested measure.
        if question and end < len(words) and words[end] == "for" and spelled.get("for") == "for":
            continue
        values: list[str] = []
        numeric = False
        for position in range(end, min(end + _RUN, len(words))):
            word = words[position]
            is_number = _NUMBER.fullmatch(word) is not None
            if position in named or (values and is_number != numeric):
                break
            numeric = is_number
            values.append(word)
        if not values:
            continue
        binding = Binding(
            column,
            " ".join(spelled.get(word, word) for word in words[start:end]),
            tuple(values),
            numeric,
            frozenset(range(start, end + len(values))),
            tuple(spelled.get(value, value) for value in values),
        )
        if binding.label not in dropped:
            found.append(binding)
    return tuple(found)
