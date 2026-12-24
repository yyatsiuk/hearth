"""Find a table's header row under a title block of titles, notes and blank rows."""

import re
from collections.abc import Iterator, Sequence
from itertools import chain, islice

from hearth.engine.table.header_groups import grouped

# Rows read before the header is chosen. The UN's population workbooks put it on row 17,
# under 16 rows of titles, citation and a group label (WPP2024, 2026-11-30 run).
LOOKAHEAD = 64
# Rows kept after the header to tell a second header row: it, three more and blank ones.
_AHEAD = 8

type Row = Sequence[object]


def filled(row: Row) -> int:
    return sum(1 for value in row if value is not None and str(value).strip())


def positional(rows: Iterator[Row]) -> Iterator[Row]:
    """The rows of a file that declares no header line, under names made from their positions.

    `text/csv; header=absent` (RFC 4180, section 3) says the first record is data. The names
    run to the widest of the first rows, as the header the rows are then read under.
    """
    window = list(islice(rows, LOOKAHEAD))
    width = max((len(row) for row in window), default=0)
    names: tuple[object, ...] = tuple(f"Column {n}" for n in range(1, width + 1))
    return chain([names] if width else [], window, rows)


def split_header(rows: Iterator[Row]) -> tuple[Row, Iterator[Row]]:
    """The header and the rows after it.

    The header is the first row that fills at least half as many cells as the widest row
    near the top (and two at least): a title, a note or a group label fills one. A sheet
    or file whose first row is the header keeps it. A row below it that only labels its
    blank or spanned cells is a second header row and joins it (`stack` below).
    """
    window = list(islice(rows, LOOKAHEAD))
    counts = [filled(row) for row in window]
    widest = max(counts, default=0)
    if not widest:
        # Only blank rows so far: the first row with any value, as before.
        return next((row for row in rows if filled(row)), ()), rows
    need = max(2, -(-widest // 2)) if widest > 1 else 1
    start = next(i for i, count in enumerate(counts) if count >= need)
    # The rows a second header row is judged by: it, and those after it that fill what it leaves.
    ahead = [*window[start + 1 :], *islice(rows, max(0, _AHEAD - len(window) + start + 1))]
    if (joined := stack(window[start], ahead)) is not None:
        return joined, chain(ahead[1:], rows)
    if (names := grouped(window[start], window[:start], _text, _label)) is not None:
        own = [_text(value) for value in window[start]]
        return tuple(map(Stacked, names, own)), chain(ahead, rows)
    return window[start], chain(ahead, rows)


# A header written in two rows: a group label over several columns, a label under each. The
# Census Bureau's city workbooks put "Population Estimate (as of July 1)" over four columns and
# 2020 to 2023 below. Read as one row, the four columns were that label and three empty cells,
# and no one could tell 2023.
# year_column's range in query.py: a label that is a year may be a number.
_YEAR = re.compile(r"(?:1[5-9]|2[0-2])\d\d")
_NUMERIC = re.compile(r"[+-]?[\d,]*\.?\d+%?")
# Rows after the labels that must fill the cells the labels leave empty.
_AFTER = 3


class Stacked(str):
    """A column named by two header rows, "Estimate (as of July 1) 2023".

    The group label and the label under it read together name the measure and the period,
    so the column is still known beside other measures. `label` is the second row's label.
    """

    __slots__ = ("label",)
    label: str

    def __new__(cls, text: str, label: str) -> "Stacked":
        named = super().__new__(cls, text)
        named.label = label
        return named

    @property
    def year(self) -> str | None:
        """The year the second row labels the column with, for a question that asks for it."""
        return self.label if _YEAR.fullmatch(self.label) else None


def _text(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).split()) if value is not None else ""


def _label(value: object) -> bool:
    """A label names a column: words, or a year. A plain number is a cell of data."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return False
    text = _text(value)
    # A heading is rarely numeric; a year is the exception that heads a column of figures.
    return not _NUMERIC.fullmatch(text) or _YEAR.fullmatch(text) is not None


def _spans(top: Sequence[str]) -> list[tuple[range, bool]]:
    """A group label with the blank cells after it (it spans them); a leading blank alone."""
    starts = [j for j, text in enumerate(top) if text]
    lead = starts[0] if starts else len(top)
    spans = [(range(j, j + 1), False) for j in range(lead)]
    ends = [*starts[1:], len(top)]
    return spans + [(range(a, b), True) for a, b in zip(starts, ends, strict=True)]


def _prefixes(top: Sequence[str], low: Sequence[str], sub: Row) -> list[str] | None:
    """The group label each column's second-row label reads under; None when it is not one.

    The labels sit only under blank or spanned cells, fill every cell of a span they touch (or
    every blank after a lone anchor: "Place" with years under the blanks beside it) and differ.
    """
    prefixes = [""] * len(top)
    for cells, anchored in _spans(top):
        given = [j for j in cells if low[j]]
        if not given:
            continue
        rest = list(cells[1:])
        whole = len(given) == len(cells) > 1
        if anchored and not whole and given != rest:
            return None
        names = [low[j] for j in given]
        if len(set(names)) != len(names) or not all(_label(sub[j]) for j in given):
            return None
        for j in given if whole else ():
            prefixes[j] = top[cells[0]]
    return prefixes


def stack(header: Row, rows: Sequence[Row]) -> Row | None:
    """The header joined with the row right below it, or None when that row is data.

    That row is a second header row when it labels only blank or spanned header cells, and
    the rows after it fill the cells it leaves empty. A data row whose first cells are blank
    fails the second test or the first (numbers under a span are not labels).
    """
    sub = rows[0] if rows else ()
    width = max(len(header), len(sub))
    top = [_text(header[j]) if j < len(header) else "" for j in range(width)]
    low = [_text(sub[j]) if j < len(sub) else "" for j in range(width)]
    padded = [*sub, *[None] * (width - len(sub))]
    prefixes = _prefixes(top, low, padded) if any(low) else None
    if prefixes is None:
        return None
    after = [row for row in rows[1:] if any(_text(v) for v in row)][:_AFTER]
    empty = [j for j in range(width) if top[j] and not low[j]]
    if not after or any(not any(j < len(r) and _text(r[j]) for r in after) for j in empty):
        return None
    names: list[object] = []
    for j in range(width):
        if not low[j]:
            names.append(header[j] if j < len(header) else None)
        elif prefixes[j]:
            names.append(Stacked(f"{prefixes[j]} {low[j]}", low[j]))
        else:
            names.append(sub[j])
    return tuple(names)


# A two-column series can put key/value metadata between its title and observations.
# ONS's CPI CSV declares "Unit","%" there. A row named Unit in ordinary data is a row.
_SERIES_HEADERS = {"title", "period", "year", "date", "time"}
_UNITS = {"unit", "units", "unit of measure", "preunit"}
_METADATA = _UNITS | {
    "cdid",
    "source dataset id",
    "series id",
    "frequency",
    "source",
    "release date",
    "next release",
    "important notes",
}


def observation(period: object) -> bool:
    return bool(re.match(r"^\d{4}\b", str(period).strip()))


def series_header(rows: Iterator[Row]) -> tuple[Row, str, Iterator[Row]]:
    """Original names for selectors and exports, plus the declared unit for display."""
    header, rows = split_header(rows)
    if len(header) != 2:
        return header, "", rows
    first = str(header[0]).strip().casefold()
    if first not in _SERIES_HEADERS | _METADATA:
        return header, "", rows
    window = [header, *islice(rows, LOOKAHEAD - 1)]
    units: set[str] = set()
    heading = 0 if first in _SERIES_HEADERS else None
    for n, row in enumerate(window):
        if not filled(row) or n == heading:
            continue
        key = str(row[0]).strip().casefold()
        if len(row) != 2:
            break
        if heading is None and key in _SERIES_HEADERS:
            heading = n
        elif key in _UNITS:
            if row[1] is not None and (value := str(row[1]).strip()):
                units.add(value)
        elif key not in _METADATA:
            if heading is not None and observation(key):
                unit = next(iter(units)) if len(units) == 1 else ""
                return window[heading], unit, chain(window[heading + 1 :], rows)
            break
    return header, "", chain(window[1:], rows)


def with_unit(name: object, unit: str) -> object:
    return f"{name} ({unit})" if unit and not str(name).endswith(f"({unit})") else name
