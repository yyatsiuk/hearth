"""Find a table's header row under a title block of titles, notes and blank rows."""

import re
from collections.abc import Iterator, Sequence
from itertools import chain, islice

# Rows read before the header is chosen. The UN's population workbooks put it on row 17,
# under 16 rows of titles, citation and a group label (WPP2024, 2026-11-30 run).
LOOKAHEAD = 64

type Row = Sequence[object]


def filled(row: Row) -> int:
    return sum(1 for value in row if value is not None and str(value).strip())


def split_header(rows: Iterator[Row]) -> tuple[Row, Iterator[Row]]:
    """The header and the rows after it.

    The header is the first row that fills at least half as many cells as the widest row
    near the top (and two at least): a title, a note or a group label fills one. A sheet
    or file whose first row is the header keeps it.
    """
    window = list(islice(rows, LOOKAHEAD))
    counts = [filled(row) for row in window]
    widest = max(counts, default=0)
    if not widest:
        # Only blank rows so far: the first row with any value, as before.
        return next((row for row in rows if filled(row)), ()), rows
    need = max(2, -(-widest // 2)) if widest > 1 else 1
    start = next(i for i, count in enumerate(counts) if count >= need)
    return window[start], chain(window[start + 1 :], rows)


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
