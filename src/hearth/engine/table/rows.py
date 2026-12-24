"""A matched row as the reply draws it: its columns, an asked year a line, one heading."""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from hearth.engine.table.header import observation, with_unit
from hearth.engine.table.query import Columns, RowMatch, year_column
from hearth.text.markdown_table import table

MAX_COLUMNS = 12


@dataclass(frozen=True, slots=True)
class Match:
    sheet: str
    header: tuple[object, ...]
    cells: tuple[object, ...]
    catalog: tuple[str, ...]
    # Every column of the row, and the question's words it holds.
    whole: tuple[tuple[object, ...], tuple[object, ...]] | None = None
    found: frozenset[str] = frozenset()
    more: tuple[tuple[object, ...], ...] = ()  # a wide row's further asked years
    chosen: tuple[int, ...] = ()  # the columns drawn, as positions in `whole`
    asked: tuple[int, ...] = ()  # the columns the question named
    value: tuple[int, ...] = ()  # the value column taken as asked when the question names none
    position: int = 0  # the row's place among the rows scanned, for a save in file order
    dated: frozenset[str] = frozenset()  # periods asked that its dates lie in: "2023 in month"
    # The source row with its header, however the reply draws it: a save writes this, so a row
    # shown as year lines (`whole` is None) is still saved as the row it is.
    record: tuple[tuple[object, ...], tuple[object, ...]] | None = None

    @property
    def left_out(self) -> tuple[int, ...]:
        return tuple(i for i in self.asked if i not in self.chosen)

    def drawn(self, chosen: tuple[int, ...]) -> "Match":
        """The same row drawn with other columns of its own header."""
        assert self.whole is not None
        header, cells = self.whole
        return replace(
            self,
            header=tuple(header[i] for i in chosen),
            cells=tuple(cells[i] for i in chosen),
            chosen=chosen,
        )

    def lines(self, *, whole: bool = False, unit: str = "") -> tuple[str, str]:
        if whole and self.whole:
            header, rows = self.whole[0], [self.whole[1]]
        else:
            header, rows = self.header, [self.cells, *self.more]
        if unit and self.whole and observation(self.whole[1][0]) and (whole or 1 in self.chosen):
            column = 1 if whole else self.chosen.index(1)
            header = tuple(
                with_unit(name, unit) if i == column else name for i, name in enumerate(header)
            )
        top, rule, *body = table([header, *rows]).split("\n")
        heading = f"{top}\n{rule}"
        return (f"{self.sheet}\n{heading}" if self.sheet else heading), "\n".join(body)


def row_item(
    name: str, header: Sequence[object], row: Sequence[object], columns: Columns, found: RowMatch
) -> Match:
    cells = tuple(row[i] if i < len(row) else None for i in range(len(header)))
    if columns.periods:
        return by_year(name, header, cells, columns, found)
    chosen = columns.projection(found.indices, MAX_COLUMNS, row=cells)
    return Match(
        name,
        tuple(header[i] for i in chosen),
        tuple(cells[i] for i in chosen),
        columns.catalog,
        (tuple(header), cells),
        found.found,
        chosen=chosen,
        asked=columns.selected,
        value=columns.value,
        record=(tuple(header), cells),
        dated=found.dated,
    )


def by_year(
    name: str,
    header: Sequence[object],
    cells: tuple[object, ...],
    columns: Columns,
    found: RowMatch,
) -> Match:
    """A wide row's asked year columns, one line each, beside its labels and unit.

    FAOSTAT's regional files hold one row per country, item and element with a column per
    year: Brazil's green coffee exports for 2015-2022 are one row and eight columns.
    """
    chosen = columns.projection(found.indices, MAX_COLUMNS - 2, periods=False, row=cells)
    labels = tuple(cells[i] for i in chosen)
    lines = [(*labels, year_column(header[p]), cells[p]) for p in columns.periods]
    return Match(
        name,
        (*(header[i] for i in chosen), "Year", "Value"),
        lines[0],
        columns.catalog,
        None,
        found.found,
        tuple(lines[1:]),
        chosen=chosen,
        asked=tuple(i for i in columns.selected if i not in columns.periods),
        record=(tuple(header), cells),
        dated=found.dated,
    )


def aligned(items: list[Match]) -> list[Match]:
    """Rows of one sheet drawn under one heading, so every cell sits under its own name.

    Each row's columns follow what it matched; the WPP2024 reply drew Nigeria's rows and
    American Samoa's under two alternating headings of 9 and 8 columns (2026-11-30).
    """
    union: dict[tuple[str, tuple[object, ...]], set[int]] = {}
    for item in items:
        if item.whole is not None and not item.more:
            union.setdefault((item.sheet, item.whole[0]), set()).update(item.chosen)

    def drawn(item: Match) -> Match:
        shared = union.get((item.sheet, item.whole[0])) if item.whole and not item.more else None
        if shared is not None and len(shared) <= MAX_COLUMNS:
            return item.drawn(tuple(sorted(shared)))
        return item

    return [drawn(item) for item in items]
