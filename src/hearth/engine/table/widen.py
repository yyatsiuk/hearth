"""The columns a reply adds to the ones a question named: the asked ones, values, a difference.

In recorded agent runs (2026-12-23) a table asked for twenty ages showed ten, a query that
named only rows returned labels with no value, and rows of a long table came back six at a
time under one label, their series left out. Each file was asked again.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence

from hearth.engine.table.query import year_column
from hearth.engine.table.rows import MAX_COLUMNS, Match
from hearth.text.markdown_table import cell

_NUMBER = re.compile(r"[-+]?[\d,]*\.?\d+(?:[eE][-+]?\d+)?%?")

type Added = Callable[[Sequence[Match]], Sequence[int]]


def _groups(items: Sequence[Match]) -> Iterator[list[int]]:
    """The items of one sheet and header, as positions; an asked year's lines stay as drawn."""
    found: dict[tuple[str, tuple[object, ...]], list[int]] = defaultdict(list)
    for n, item in enumerate(items):
        if item.whole is not None:
            found[item.sheet, item.whole[0]].append(n)
    yield from found.values()


def widened(items: Sequence[Match], added: Added, share: float = 1.0) -> list[Match]:
    """The items drawn with the first `share` of the columns `added` names for their sheet."""
    drawn = list(items)
    for places in _groups(items):
        group = [items[n] for n in places]
        extra = list(added(group))
        extra = extra[: max(1, round(len(extra) * share))] if extra else []
        columns = tuple(sorted({i for item in group for i in item.chosen} | set(extra)))
        for n in places if extra else ():
            drawn[n] = items[n].drawn(columns)
    return drawn


def _cells(item: Match) -> tuple[object, ...]:
    assert item.whole is not None
    return item.whole[1]


def _numeric(text: str) -> bool:
    return bool(_NUMBER.fullmatch(text))


def asked(group: Sequence[Match]) -> Sequence[int]:
    """Every column the question names, however many."""
    return sorted({i for item in group for i in item.left_out})


def values(group: Sequence[Match]) -> Sequence[int]:
    """The columns that hold a value in these rows, up to a table's width: numbers
    before text, from the left, but a column per year from the latest."""
    header = group[0].whole[0] if group[0].whole else ()
    drawn = {i for item in group for i in item.chosen}
    free = [
        i
        for i in range(len(header))
        if i not in drawn and any(cell(_cells(item)[i]) for item in group)
    ]
    years = [i for i in free if year_column(header[i])]
    numbers = [i for i in free if i not in years and _numeric(cell(_cells(group[0])[i]))]
    rest = [i for i in free if i not in years and i not in numbers]
    order = [*numbers, *sorted(years, reverse=True), *rest]
    return order[: max(0, MAX_COLUMNS - len(drawn))]


def differing(group: Sequence[Match]) -> Sequence[int]:
    """Columns that tell apart rows whose drawn labels read the same, when most do and the
    question names no value column.

    Such a column has few values ("Series", "Sex"); one with a value a row is a measure.
    """
    width = len(_cells(group[0]))
    drawn = sorted({i for item in group for i in item.chosen})
    value = {i for item in group for i in item.value}
    labels = [i for i in drawn if i not in value]
    rows = [tuple(cell(value) for value in _cells(item)) for item in group]
    few = [
        i
        for i in range(width)
        if i not in drawn and 1 < len({row[i] for row in rows}) <= len(rows) // 2
    ]

    def kinds(columns: Sequence[int]) -> int:
        return len({tuple(row[i] for i in columns) for row in rows})

    found: list[int] = []
    if not value or 2 * kinds(labels) > len(rows):
        return found
    while few and kinds([*labels, *found]) < len(rows) and len(drawn) + len(found) < MAX_COLUMNS:
        best = max(few, key=lambda i: kinds([*labels, *found, i]))
        if kinds([*labels, *found, best]) == kinds([*labels, *found]):
            break
        found.append(best)
        few.remove(best)
    return found


def lists_named(items: Sequence[Match]) -> bool:
    """Whether a column the question names gives these rows something to list: its cells
    differ. "Subcategory Fire" names a column whose every shown cell is Fire."""
    for places in _groups(items):
        group = [items[n] for n in places]
        for i in {i for item in group for i in item.asked if i not in item.value}:
            if len({cell(_cells(item)[i]) for item in group}) > 1:
                return True
    return False
