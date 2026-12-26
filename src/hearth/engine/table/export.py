"""Write every row a save asks for: a whole workbook or CSV, or every row a query matched.

Saving Caltrans's public truck-count workbook wrote the bounded reading, the first 200 rows of
the sheet, and said nothing of it (2026-11-30). A save now writes all rows of all
sheets, or every matched row with a query: CSV for a .csv path, otherwise one Markdown table
per sheet under a "## Sheet:" heading. The reply says how many rows and sheets were written
and why a save stopped short.
"""

import csv
import io
import json
import math
import re
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from datetime import time as time_of_day
from itertools import islice
from pathlib import Path
from typing import TextIO

from hearth.engine.office.formulas import UNSAVED
from hearth.engine.office.sheets import open_book
from hearth.engine.table.archive import is_book, layout
from hearth.engine.table.delimited import PLAIN, Declared
from hearth.engine.table.header import filled, positional, split_header
from hearth.engine.table.query import Query
from hearth.engine.table.scan import Opener, Scan, _dialect, _opener, select_bound
from hearth.text.markdown_table import cell

# Rows of a query's answer held for a save; past them the save says it is partial.
EXPORT_ROWS = 20_000
OUTPUT_CAP = 1024**3  # bytes a save writes at most

# A spreadsheet runs a cell that starts with one of these as a formula, so a text cell taken
# from a third-party file (`=HYPERLINK(...)`) is quoted in a saved .csv. A plain signed number
# is left alone: `-5` is data, and quoting it would turn every negative figure into text.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"[-+]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?%?")


def _safe_csv_cell(text: str) -> str:
    if text.startswith(_FORMULA_START) and not _PLAIN_NUMBER.fullmatch(text):
        return "'" + text
    return text


def source_text(value: object) -> str:
    """A value's text as the source holds it: a date without its midnight, nothing else changed.

    A CSV save writes this; Markdown's escaped pipes and collapsed whitespace are not the data.
    (Not in `markdown_table`: that file's content keys every stored reading.)
    """
    if isinstance(value, datetime) and value.time() == time_of_day():
        value = value.date()  # spreadsheets store dates as midnight timestamps
    return "" if value is None else str(value)


type Sheet = tuple[str, Sequence[object], Iterator[Sequence[object]]]


class _Writer:
    def __init__(self, stream: TextIO, fmt: str, sheets: int) -> None:
        self.stream, self.fmt, self.several = stream, fmt, sheets > 1
        self.rows = self.sheets = self.written = 0
        self.unsaved = 0  # formula cells with no stored result, written as their mark
        self.stopped = ""
        self.matched: int | None = None
        self.exact = True  # False when `matched` counts only the rows read before a scan stopped
        self.notes: list[str] = []  # how the query was read, as the inline reply says it

    def _text(self, text: str) -> None:
        self.written += len(text.encode())
        self.stream.write(text)

    def _csv(self, cells: Sequence[str]) -> None:
        buffer = io.StringIO()
        csv.writer(buffer).writerow([_safe_csv_cell(text) for text in cells])
        self._text(buffer.getvalue())

    def sheet(self, name: str, header: Sequence[object]) -> None:
        self.sheets += 1
        if self.fmt == "csv":
            # The source's own header text: Markdown's collapsed spaces and `\|` are not data.
            names = [source_text(value) for value in header]
            self._csv(["Sheet", *names] if self.several else names)
            return
        names = [cell(value) for value in header]
        lead = "\n" if self.sheets > 1 else ""
        title = f"## Sheet: {name}" if name else "## Rows"
        self._text(f"{lead}{title}\n\n| " + " | ".join(names) + " |\n")
        self._text("|" + "---|" * max(1, len(names)) + "\n")

    def row(self, name: str, cells: Sequence[object]) -> bool:
        """Write one data row; False once the size cap is reached."""
        if self.written > OUTPUT_CAP:
            self.stopped = f"the {OUTPUT_CAP // 1024**3} GiB size cap for a saved file"
            return False
        texts = [cell(value) for value in cells]
        self.unsaved += sum(text.startswith(UNSAVED) for text in texts)
        if self.fmt == "csv":
            sources = [source_text(value) for value in cells]
            self._csv([name, *sources] if self.several else sources)
        else:
            # `cell` escapes the pipes: escaping them again wrote `\\|`, a backslash and a column.
            self._text("| " + " | ".join(texts) + " |\n")
        self.rows += 1
        return True


type WriterFor = Callable[[int], _Writer]


def _codec(opened: Opener, encoding: str) -> str:
    """UTF-8 unless the first megabyte says otherwise; a stream cannot restart midway."""
    if encoding != "utf-8-sig":
        return encoding
    with opened() as raw:
        sample = raw.read(1024**2)
    try:
        sample.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        # A cut multi-byte character at the sample's end is not an error.
        if error.start < len(sample) - 3:
            return "cp1252"
    return encoding


def _delimited_rows(opened: Opener, encoding: str, declared: Declared) -> Iterator[Sheet]:
    codec = _codec(opened, encoding)
    dialect = _dialect(opened, codec, declared)
    with (
        opened() as raw,
        io.TextIOWrapper(raw, encoding=codec, errors="replace", newline="") as source,
    ):
        records = csv.reader(source, dialect, strict=True)
        header, rest = split_header(records if declared.header else positional(records))
        if header:
            yield "", header, rest


def _sheets(
    path: Path, encoding: str, stop_at: float, declared: Declared
) -> tuple[int, Iterator[Sheet]]:
    workbook, archive = layout(path)
    if not workbook:
        member = archive.member.filename if archive else None
        opened = _opener(path, member)
        return 1, _delimited_rows(opened, encoding, declared.named(member) if member else declared)
    from openpyxl import load_workbook  # noqa: PLC0415 - workbooks only

    from hearth.engine.table.xlsx import sheets  # noqa: PLC0415

    def each() -> Iterator[Sheet]:
        expired = lambda: time.monotonic() >= stop_at  # noqa: E731
        for name, rows in sheets(path, Query.parse(""), lambda labels: False, expired):
            header, rest = split_header(iter(rows))
            if header:
                yield name, header, rest

    if is_book(path):
        # Counted by titles: the sheets are read once, as they are written.
        book_titles = open_book(path.read_bytes())
        assert book_titles is not None
        return len(book_titles[0]), each()
    with path.open("rb") as stream:
        book = load_workbook(stream, read_only=True)
        try:
            # Sheets with rows: Caltrans's truck workbook has an empty "Preface" sheet.
            count = sum(
                any(filled(row) for row in islice(sheet.iter_rows(values_only=True), 64))
                for sheet in book.worksheets
            )
        finally:
            book.close()

    return count, each()


def _whole(
    path: Path, encoding: str, stop_at: float, writer_for: WriterFor, declared: Declared
) -> _Writer:
    count, sheets = _sheets(path, encoding, stop_at, declared)
    writer = writer_for(count)
    for name, header, rows in sheets:
        writer.sheet(name, header)
        for row in rows:
            if time.monotonic() >= stop_at:
                writer.stopped = "the time limit"
                return writer
            if filled(row) and not writer.row(name, row):
                return writer
    return writer


def _matched(
    path: Path, query: str, encoding: str, stop_at: float, writer_for: WriterFor, declared: Declared
) -> _Writer:
    plan = Scan(capacity=EXPORT_ROWS, stop_at=stop_at, declared=declared)
    selection = select_bound(path, Query.parse(query), 2400, encoding, plan)
    selection.settle()
    items = sorted(selection.sample, key=lambda item: item.position)
    tables = list(dict.fromkeys((item.sheet, item.record[0]) for item in items if item.record))
    writer = writer_for(len(tables))
    writer.matched = selection.matches
    writer.exact = not (selection.partial or selection.timed_out)
    writer.notes = selection.notes()
    current: tuple[str, Sequence[object]] | None = None
    for item in items:
        assert item.record is not None
        if (item.sheet, item.record[0]) != current:
            current = (item.sheet, item.record[0])
            writer.sheet(item.sheet, item.record[0])
        if not writer.row(item.sheet, item.record[1]):
            break
    if selection.timed_out:
        writer.stopped = "the time limit"
    elif (selection.partial or selection.matches > len(items)) and not writer.stopped:
        # The rows the scan kept fell short of the rows it counted: the cap is all it can say.
        writer.stopped = f"{EXPORT_ROWS:,} rows, the most a save of matched rows holds"
    return writer


def export_rows(
    path: Path,
    query: str,
    encoding: str,
    budget_s: float | None,
    target: str,
    fmt: str,
    declared: Declared = PLAIN,
) -> str:
    """Write the rows to `target`; the counts as JSON for the reply."""
    stop_at = math.inf if budget_s is None else time.monotonic() + budget_s
    with Path(target).open("w", encoding="utf-8", newline="") as stream:

        def writer_for(sheets: int) -> _Writer:
            return _Writer(stream, fmt, sheets)

        if query.strip():
            writer = _matched(path, query, encoding, stop_at, writer_for, declared)
        else:
            writer = _whole(path, encoding, stop_at, writer_for, declared)
    return json.dumps(
        {
            "rows": writer.rows,
            "sheets": writer.sheets,
            "bytes": writer.written,
            "stopped": writer.stopped,
            "matched": writer.matched,
            "unsaved": writer.unsaved,
            "matched_exact": writer.exact,
            "notes": writer.notes,
            "format": fmt,
        }
    )
