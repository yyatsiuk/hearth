"""Place financial figures only where recurring right edges identify their columns."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

from hearth.engine.pdf_open_tables import Cell, line_cell
from hearth.engine.pdf_structure import Line

_CURRENCY = "$€£¥"
CURRENCY_MARKS = frozenset(_CURRENCY)
_SUFFIX = frozenset({"%"})
_VALUE = re.compile(
    r"(?:[-\u2013\u2014\u2212]|N/?[AM]|"
    r"[$€£¥]?\s*(?:\(\s*[$€£¥]?\s*)?[-+\u2212]?(?:\d[\d.,]*|\.\d+)"
    r"(?:[ \u00a0\u202f]\d{3})*\s*%?\)?\s*[%BMK]?(?:[*†‡¹²³⁴⁵⁶⁷⁸⁹⁰]+|<sup>[^<>]+</sup>)?)",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Number:
    core: Cell
    prefix: Cell | None = None
    suffix: Cell | None = None

    @property
    def text(self) -> str:
        return " ".join(part.text for part in (self.prefix, self.core, self.suffix) if part)


def figures(lines: Sequence[Line]) -> tuple[Number, ...] | None:
    cells: list[Cell] = []
    for line in lines:
        # Preserve spaces in a printed thousands group, as well as currency and unit spacing.
        if not line.figure_words or (
            _VALUE.fullmatch(line.text) and line.figure_words[-1][2] not in _SUFFIX
        ):
            cells.append(line_cell(line))
        else:
            cells.extend(Cell(*part) for part in line.figure_words)
    values: list[Number] = []
    prefix = None
    for cell in cells:
        if cell.text in CURRENCY_MARKS and prefix is None:
            prefix = cell
        elif cell.text in _SUFFIX and values and prefix is None and values[-1].suffix is None:
            last = values[-1]
            values[-1] = Number(last.core, last.prefix, cell)
        elif _VALUE.fullmatch(cell.text):
            values.append(Number(cell, prefix))
            prefix = None
        else:
            return None
    return None if prefix else tuple(values)


def bands(
    columns: Sequence[Cell], rows: Sequence[tuple[Number, ...]], size: float
) -> tuple[float, ...]:
    """Require repeated complete rows that agree with all printed leaf positions."""
    complete = [
        tuple(number.core.right for number in row)
        for row in rows
        if len(row) == len(columns)
        and all(_under(number.core, leaf, size) for number, leaf in zip(row, columns, strict=True))
    ]
    if len(complete) < 2:
        return ()
    edges = tuple(median(ends) for ends in zip(*complete, strict=True))
    # A shifted or crossing assignment is worse than leaving the statement in prose.
    if any(b - a < size for a, b in pairwise(edges)):
        return ()
    return edges


def _under(value: Cell, leaf: Cell, size: float) -> bool:
    return (
        value.left <= leaf.right + size * 1.5
        and leaf.left - size * 0.6 <= value.right <= leaf.right + size * 3
    )


def place(
    figures: tuple[Number, ...], columns: Sequence[Cell], edges: Sequence[float], size: float
) -> tuple[str, ...]:
    values = [""] * len(columns)
    previous = -1
    for number in figures:
        dest = [
            i
            for i, (leaf, edge) in enumerate(zip(columns, edges, strict=True))
            if abs(number.core.right - edge)
            <= size * (2 if number.core.text.upper() in {"NM", "NA", "N/A"} else 1)
            and _under(number.core, leaf, size)
        ]
        if len(dest) != 1:
            return ()
        i = dest[0]
        left = (number.prefix or number.core).left
        right = (number.suffix or number.core).right
        if (
            i <= previous
            or (i > 0 and left <= edges[i - 1])
            or (i + 1 < len(edges) and right >= columns[i + 1].center)
        ):
            return ()
        values[i] = number.text
        previous = i
    return tuple(values)
