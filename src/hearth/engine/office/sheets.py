"""Sheets and rows of old Excel (XLS) and OpenDocument (ODS) spreadsheets.

Both readers give the same shape, a title and its rows, so the Markdown of a whole read and
the table query's scan (engine/table) read them as they read an XLSX workbook.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator, Sequence
from typing import IO, Any

from lxml import etree

from hearth.engine.office.kinds import package_kind
from hearth.engine.office.limits import (
    MAX_COLUMNS,
    MAX_ROWS,
    check_expansion,
    not_shown,
    trimmed,
)
from hearth.text.markdown_table import table

type Rows = Iterator[list[object]]
type Sheets = Iterator[tuple[str, Rows]]

# The most a spreadsheet program allows; a repeat count past them is padding or a bomb.
MAX_WIDTH = 16384
MAX_SHEET_ROWS = 1024**2

_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_CELLS = (f"{_TABLE}table-cell", f"{_TABLE}covered-table-cell")


def _number(value: float) -> object:
    return int(value) if value.is_integer() and abs(value) < 1e15 else value


def _xls_value(value: object) -> object:
    if value == "":
        return None
    return _number(value) if isinstance(value, float) else value


def _xls(body: bytes) -> tuple[list[str], Sheets]:
    from python_calamine import CalamineWorkbook  # noqa: PLC0415 - loads only for these files

    book = CalamineWorkbook.from_filelike(io.BytesIO(body))

    def rows(title: str) -> Rows:
        sheet = book.get_sheet_by_name(title)
        # Its rows start at the top of the sheet, but at the first filled column.
        left = sheet.start[1] if sheet.start else 0
        for row in sheet.iter_rows():
            yield [None] * left + [_xls_value(value) for value in row]

    titles = book.sheet_names
    return titles, ((title, rows(title)) for title in titles)


def _ods_value(cell: Any) -> object:
    kind = cell.get(f"{_OFFICE}value-type")
    if kind in {"float", "percentage", "currency"}:
        try:
            return _number(float(cell.get(f"{_OFFICE}value", "")))
        except ValueError:
            pass
    if kind == "boolean":
        return cell.get(f"{_OFFICE}boolean-value") == "true"
    if kind == "date":
        value = cell.get(f"{_OFFICE}date-value", "")
        return value.removesuffix("T00:00:00").replace("T", " ")
    # A string, and the shown form of anything else; a comment on the cell is not its value.
    paragraphs = [p for p in cell if p.tag in (f"{_TEXT}p", f"{_TEXT}h")]
    text = "\n".join("".join(p.itertext()) for p in paragraphs)
    return text or None


def _repeat(element: Any, name: str) -> int:
    try:
        return max(1, int(element.get(f"{_TABLE}{name}", "1")))
    except ValueError:
        return 1


def _ods_row(row: Any) -> list[object]:
    values: list[object] = []
    blank = 0
    for cell in row:
        if cell.tag not in _CELLS:
            continue
        count = _repeat(cell, "number-columns-repeated")
        if (value := _ods_value(cell)) is None:
            blank += count
            continue
        if len(values) + blank >= MAX_WIDTH:
            break
        values += [None] * blank + [value] * min(count, MAX_WIDTH - len(values) - blank)
        blank = 0
    return values


def _parse(source: IO[bytes]) -> Any:
    return etree.iterparse(
        source,
        events=("start", "end"),
        tag=(f"{_TABLE}table", f"{_TABLE}table-row"),
        resolve_entities=False,
        no_network=True,
    )


def _ods_rows(events: Any) -> Rows:
    """One table's rows, read from the shared parse up to the table's end."""
    given, blank = 0, 0
    for event, element in events:
        if element.tag == f"{_TABLE}table":
            if event == "end":
                return
            continue
        if event == "start":
            continue
        count = _repeat(element, "number-rows-repeated")
        values = _ods_row(element)
        element.clear()
        while element.getprevious() is not None:
            del element.getparent()[0]
        if not values:
            blank += count
            continue
        # Blank rows count only when a row follows them: files pad a sheet to its last row.
        yield from ([] for _ in range(min(blank, MAX_SHEET_ROWS - given)))
        given += min(blank, MAX_SHEET_ROWS - given)
        for _ in range(min(count, MAX_SHEET_ROWS - given)):
            yield list(values)
        given += min(count, MAX_SHEET_ROWS - given)
        blank = 0


def _ods(body: bytes) -> tuple[list[str], Sheets]:
    check_expansion(body, "ods")
    archive = zipfile.ZipFile(io.BytesIO(body))
    with archive.open("content.xml") as source:
        titles = [
            element.get(f"{_TABLE}name", "")
            for event, element in _parse(source)
            if event == "start" and element.tag == f"{_TABLE}table"
        ]

    def each() -> Sheets:
        with archive, archive.open("content.xml") as source:
            events = _parse(source)
            for event, element in events:
                if event == "start" and element.tag == f"{_TABLE}table":
                    rows = _ods_rows(events)
                    yield element.get(f"{_TABLE}name", ""), rows
                    for _ in rows:  # a sheet left unread is passed over
                        pass

    return titles, each()


def open_book(body: bytes) -> tuple[list[str], Sheets] | None:
    """The sheet titles and sheets of an XLS or ODS file; None for any other file."""
    kind = package_kind(body)
    if kind == "xls":
        return _xls(body)
    return _ods(body) if kind == "ods" else None


def _section(title: str, rows: Rows) -> str:
    total = 0

    def counted() -> Iterator[Sequence[object]]:
        nonlocal total
        for row in rows:
            total += 1
            yield row

    source = counted()
    kept, more, _ = trimmed(source)
    for _row in source:  # the heading states the sheet's whole length
        pass
    columns = max((len(row) for row in kept), default=0)
    wide = columns >= MAX_COLUMNS
    lines = [f"## Sheet: {title} ({total} rows x {columns}{'+' if wide else ''} columns)", ""]
    lines.append(table(kept) if kept else "The sheet is empty.")
    if more or wide:
        lines += [
            "",
            f"Showing the first {MAX_ROWS} rows and {MAX_COLUMNS} columns; the rest "
            "of the sheet is not included.",
        ]
    elif (blank := total - len(kept)) > 0:
        lines += ["", not_shown(blank, "trailing blank row")]
    return "\n".join(lines)


def book_markdown(body: bytes) -> str:
    book = open_book(body)
    if book is None:
        raise ValueError("Not a spreadsheet")
    return "\n\n".join(_section(title, rows) for title, rows in book[1])
