"""Project a bounded HTML grid using the source cells shared by its columns."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby
from unicodedata import category


@dataclass(frozen=True, eq=False, slots=True)
class Cell:
    """Identity is the source cell: two cells with the same figure are still distinct."""

    text: str
    top: int
    bottom: int
    heading: bool = False


type Column = tuple[Cell | None, ...]


def _occupied(columns: Sequence[Column]) -> list[Column]:
    """Keep a column wherever it carries a cell its neighbors cannot account for."""
    kept: list[tuple[Column, set[Cell]]] = []
    for column in columns:
        cells = {cell for cell in column if cell is not None}
        if not cells:
            continue
        # A subset has only empty slots or spans already represented in the adjacent column.
        while kept and kept[-1][1] <= cells:
            kept.pop()
        if not kept or not cells <= kept[-1][1]:
            kept.append((column, cells))
    return [column for column, _ in kept]


# Accept grouped decimals, accounting negatives, and the dash printed in place of a zero.
_AMOUNT = re.compile(r"(?:[+\u2212-]?\(?[.,]?\d[\d.,'\u2019\s]*\)?|[—\u2013-])")


def _unit(text: str) -> bool:
    return len(text) == 1 and (category(text) == "Sc" or text in "%٪\uff05")


def _pairs(units: Column, amounts: Column) -> dict[Cell, Cell]:
    pairs: dict[Cell, Cell] = {}
    for unit, amount in zip(units, amounts, strict=True):
        if unit is None or unit is amount:
            continue
        # A separate heading, unrelated value or different rowspan makes this join ambiguous.
        if (
            unit.heading
            or not _unit(unit.text)
            or amount is None
            or amount.heading
            or (unit.top, unit.bottom) != (amount.top, amount.bottom)
            or not _AMOUNT.fullmatch(amount.text.strip("*"))
        ):
            return {}
        pairs[unit] = amount
    return pairs


def _join_units(columns: list[Column]) -> list[Column]:
    replacements: dict[Cell, Cell] = {}
    for x, column in enumerate(columns):
        if not any(cell and _unit(cell.text) for cell in column):
            continue
        neighbors = [
            (i, pairs)
            for i in (x - 1, x + 1)
            if 0 <= i < len(columns)
            and (pairs := _pairs(column, columns[i]))
            # A figure that already took the sign on its other side cannot take this one.
            and not any(amount in replacements for amount in pairs.values())
        ]
        # Either position is legitimate for a currency symbol; a two-sided match is ambiguous.
        if len(neighbors) != 1:
            continue
        index, pairs = neighbors[0]
        if any(cell in replacements for cell in (*pairs, *pairs.values())):
            continue
        for unit, amount in pairs.items():
            text = unit.text + amount.text if x < index else amount.text + unit.text
            replacements[unit] = replacements[amount] = Cell(text, unit.top, unit.bottom)
    if not replacements:
        return columns
    return _occupied(
        [tuple(replacements.get(c, c) if c else None for c in column) for column in columns]
    )


@dataclass(frozen=True, slots=True)
class Projection:
    """Three readings of one grid, for finding the header, naming columns and writing rows."""

    once: list[list[str]]  # Each cell at its first slot only.
    headings: list[list[str]]  # Each cell in every slot it covers.
    body: list[list[str]]  # Each cell once per row it covers.


def _figure(text: str) -> bool:
    core = "".join(ch for ch in text if not (_unit(ch) or ch in "* "))
    return bool(core) and bool(_AMOUNT.fullmatch(core))


def project(grid: list[list[Cell | None]]) -> Projection:
    columns = _join_units(_occupied(list(zip(*grid, strict=True))))
    once: list[list[str]] = []
    headings: list[list[str]] = []
    body: list[list[str]] = []
    for y, row in enumerate(zip(*columns, strict=True)):
        first, every, repeated = [""] * len(row), [""] * len(row), [""] * len(row)
        start = 0
        for cell, slots in groupby(row):
            stop = start + sum(1 for _ in slots)
            if cell:
                # GFM has no colspan: name a range when distinct output columns still share it.
                # A cell across the whole table is a section line and needs no range.
                partial = stop > start + 1 and stop - start < len(row)
                scope = f" (columns {start + 1}-{stop})" if partial else ""
                every[start:stop] = [cell.text] * (stop - start)
                if cell.top == y:
                    first[start] = cell.text + scope
                # A label repeated down its rows keeps a row readable when it is quoted alone.
                # A figure repeated would read as several figures.
                if cell.top == y or not _figure(cell.text):
                    repeated[start] = cell.text + scope
            start = stop
        once.append(first)
        headings.append(every)
        body.append(repeated)
    return Projection(once, headings, body)
