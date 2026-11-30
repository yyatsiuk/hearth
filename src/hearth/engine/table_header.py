"""Find a table's header row under a title block of titles, notes and blank rows."""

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
