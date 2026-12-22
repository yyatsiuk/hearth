"""The part of a list a question asks for by a value it repeats, and room to show it.

"Kayak winners by year" names a value of a yearly results table's class column, "2024 2023
skippers" two values of its year column: the rows carrying them are the list asked
for, though the whole table is far too long. A list or part that fits the budget alone
takes it from the blocks that hold the fewest of the question's words.
"""

import re
from collections.abc import Callable, Sequence

from hearth.answers.passages.blocks import Block, assemble

type Terms = Callable[[str], frozenset[str]]

_REPEATS = 3  # rows for each value of a column before it reads as a category
_YEAR = re.compile(r"(?:19|20)\d{2}")
_PLAIN_ANSWERS = frozenset(("yes", "no", "none", "n/a", "tbd", "tba", "other", "unknown"))


def _category(value: str) -> bool:
    if _YEAR.fullmatch(value):
        return True
    return len(value) >= 3 and value.casefold() not in _PLAIN_ANSWERS and value[0].isalpha()


def asked_values(
    rows: Sequence[Sequence[str]], question: frozenset[str], headings: frozenset[str], terms: Terms
) -> dict[int, frozenset[str]]:
    """Per column, the repeated values the question writes: those that are no heading."""
    found: dict[int, frozenset[str]] = {}
    for j in range(max(map(len, rows), default=0)):
        column = [row[j] for row in rows if j < len(row) and row[j]]
        distinct = frozenset(column)
        if len(distinct) < 2 or len(column) < _REPEATS * len(distinct):
            continue
        named = frozenset(
            value
            for value in distinct
            if _category(value) and (words := terms(value)) and words <= question - headings
        )
        if named:
            found[j] = named
    return found


def carries(row: Sequence[str], asked: dict[int, frozenset[str]]) -> bool:
    """Any of one column's asked values, and every column that has asked values."""
    return all(j < len(row) and row[j] in values for j, values in asked.items())


def make_room(
    added: Sequence[Block],
    rest: Sequence[Block],
    stay: Sequence[Block],
    question: frozenset[str],
    terms: Terms,
    limit: int,
) -> tuple[Block, ...]:
    """The other blocks that still fit beside a list: `stay`, then those holding more of it."""

    def held(block: Block) -> int:
        return len(question & terms(" ".join((block.text, *(h.title for h in block.path)))))

    kept: tuple[Block, ...] = ()
    for block in sorted(rest, key=lambda b: (b not in stay, -held(b), b.start)):
        trial = tuple(sorted((*added, *kept, block), key=lambda b: b.start))
        if len(assemble(trial)[0]) <= limit:
            kept = (*kept, block)
    return kept
