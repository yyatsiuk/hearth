"""Is a text body a delimited table, whatever media type its server gave it?

OECD's SDMX API answers CSV as application/vnd.sdmx.data+csv, which was saved as binary
(2026-11-30 statistics run); other services answer text/plain or a generic binary type.
"""

import csv
import io
import re
from collections import Counter

SAMPLE_CHARS = 64 * 1024
_RECORDS = 200
# Rows above the header (titles, notes, blank lines) that a table may carry.
_TITLE_ROWS = 16
_DECLARED = {
    "text/csv",
    "text/x-csv",
    "text/comma-separated-values",
    "text/tab-separated-values",
    "application/csv",
    "application/x-csv",
}
_FILENAME = re.compile(r"""filename\*?=[^;]*?\.(?:csv|tsv)["']?\s*(?:;|$)""", re.I)


def declared(content_type: str, disposition: str = "") -> bool:
    """The server says this is CSV: a CSV media type or a .csv attachment name."""
    mime = content_type.partition(";")[0].strip().lower()
    return mime in _DECLARED or mime.endswith("+csv") or bool(_FILENAME.search(disposition))


def _records(sample: str, delimiter: str, cut: bool) -> list[list[str]]:
    reader = csv.reader(io.StringIO(sample), delimiter=delimiter)
    try:
        records = [row for _, row in zip(range(_RECORDS + 1), reader, strict=False)]
    except csv.Error:
        return []
    # A record cut by the sample's end is not evidence either way.
    if cut or len(records) > _RECORDS:
        records = records[:-1]
    return [row for row in records if any(cell.strip() for cell in row)]


def _consistent(records: list[list[str]], minimum: int) -> int:
    """The table's width when most records share it, else 0."""
    widths = Counter(len(row) for row in records if len(row) >= minimum)
    if not widths:
        return 0
    width, count = widths.most_common(1)[0]
    start = next(i for i, row in enumerate(records) if len(row) == width)
    body = records[start:]
    if start > _TITLE_ROWS or count < 2 or count < 0.9 * len(body):
        return 0
    header = records[start]
    # A header names its columns in short labels; a log line's message is long prose.
    if max(len(cell) for cell in header) > 120 or len(set(header)) < width // 2:
        return 0
    return width


def delimited(text: str, *, declared_csv: bool) -> bool:
    """A table of at least two columns (three when the server did not call it CSV).

    An HTML page or a JSON document is never a table. A log whose lines hold a varying
    number of commas fails the consistent-width test; a two-column log line
    ("12:00:01,123 INFO ...") is not taken for CSV unless the server says it is.
    """
    sample = text[:SAMPLE_CHARS]
    head = sample.lstrip()[:1]
    if not head or head in "<{[" or "\x00" in sample:
        return False
    cut = len(text) > len(sample)
    minimum = 2 if declared_csv else 3
    return any(_consistent(_records(sample, delimiter, cut), minimum) for delimiter in ",\t;|")
