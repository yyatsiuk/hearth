"""Stream worksheet rows, decoding cells with the workbook's own styles and shared strings."""

from collections.abc import Callable, Container, Iterator, Sequence
from functools import cache
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from lxml import etree
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._reader import WorkSheetParser

from hearth.engine.office.formulas import Formulas
from hearth.engine.office.sheets import open_book
from hearth.engine.table.archive import is_book
from hearth.engine.table.header import LOOKAHEAD
from hearth.engine.table.query import Query

MAX_WIDTH = 16384
MAX_EXPANDED = 768 * 1024**2
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_TYPED = etree.XPath("./s:c[@t and @t!='n']", namespaces={"s": _NS})
_REFERENCES = etree.XPath("./s:c/@r", namespaces={"s": _NS}, smart_strings=False)


def _no_columns() -> Sequence[int]:
    return ()


def _never(row: Sequence[object]) -> bool:
    return False


def _rows(
    sheet: Any,
    query: Query,
    skip: Callable[[frozenset[str]], bool],
    expired: Callable[[], bool],
    bound: Callable[[], Sequence[int]] = _no_columns,
    excluded: Callable[[Sequence[object]], bool] = _never,
) -> Iterator[list[object]]:
    book = sheet.parent
    shared = {
        str(i): match
        for i, text in enumerate(sheet._shared_strings)
        if text and (match := query.label(text)[0])
    }
    nonempty = 0
    # A formula whose result the file never stored is a cell, not a blank (office/formulas.py).
    formulas = Formulas()
    with sheet._get_source() as source:
        parser = WorkSheetParser(
            source,
            sheet._shared_strings,
            data_only=True,
            epoch=book.epoch,
            date_formats=book._date_formats,
            timedelta_formats=book._timedelta_formats,
        )
        rows = etree.iterparse(
            source, events=("end",), tag=f"{{{_NS}}}row", resolve_entities=False, no_network=True
        )
        for n, (_, row) in enumerate(rows):
            if len(row) > MAX_WIDTH:
                raise ValueError("Too many columns")
            # Skipped rows never reach the caller, so the time limit is watched here too.
            if n % 256 == 0 and expired():
                return
            # Rows are kept by the question's words their labels hold. Skip decoding a row
            # whose shared-string labels cannot be kept beside the keys already found. The
            # rows the header is chosen from are always decoded: a later sheet skipped its
            # header row after an earlier sheet's match (WPP2024's second sheet, 2026-11-30).
            decoded = n < LOOKAHEAD or nonempty < 2
            columns = () if decoded else bound()
            if columns and _excluded(row, parser, columns, excluded):
                # A later row's shared formula may come from this one (office/formulas.py).
                formulas.unsaved(row)
            elif (
                decoded
                or columns  # a bound sheet is matched row by row: labels never skip (Selection)
                or (labels := _labels(row, shared)) is None
                or not skip(labels)
            ):
                _, cells = parser.parse_row(row)
                width = max((cell["column"] for cell in cells), default=0)
                if width > MAX_WIDTH:
                    raise ValueError("Invalid worksheet column")
                values: list[object] = [None] * width
                for cell in cells:
                    values[cell["column"] - 1] = cell["value"]
                for column, mark in formulas.unsaved(row).items():
                    values[column - 1] = mark
                nonempty += any(v is not None and v != "" for v in values)
                yield values
            row.clear()
            while row.getprevious() is not None:
                del row.getparent()[0]


@cache
def _letters(column: int) -> str:
    return str(get_column_letter(column + 1))


def _bound_cells(row: Any, parser: WorkSheetParser, columns: Sequence[int]) -> list[object] | None:
    """The row's bound cells alone, decoded as the whole row would; None when it needs the rest.

    A cell is read where its position says it is and its own reference agrees. A short or
    sparse row, a blank or formula cell, a repeated reference or a column past the sheet's
    last is decoded with its row, which reports it (`_rows`).
    """
    if len(row) <= columns[-1]:
        return None
    # A later duplicate overrides an earlier cell, even across unrequested columns.
    number = row.get("r")
    refs = _REFERENCES(row)
    if (
        not number
        or len(refs) != len(row)
        or any(ref != _letters(i) + number for i, ref in enumerate(refs))
    ):
        return None
    cells: list[object] = [None] * (columns[-1] + 1)
    for column in columns:
        cell = row[column]
        if (value := parser.parse_cell(cell)["value"]) is None:
            return None
        cells[column] = value
    return cells


def _excluded(
    row: Any,
    parser: WorkSheetParser,
    columns: Sequence[int],
    excluded: Callable[[Sequence[object]], bool],
) -> bool:
    cells = _bound_cells(row, parser, columns)
    return cells is not None and excluded(cells)


def _labels(row: Any, shared: dict[str, str]) -> frozenset[str] | None:
    """The question's words a row's shared strings hold; None when other text must decode."""
    labels: set[str] = set()
    for cell in _TYPED(row):
        # Inline and formula strings need the regular decoder, including rich text.
        if cell.get("t") in {"inlineStr", "str", "e"}:
            return None
        if cell.get("t") == "s" and (label := shared.get(cell.findtext(f"{{{_NS}}}v", ""))):
            labels.update(label.split())
    return frozenset(labels)


def _book_sheets(
    path: Path,
    expired: Callable[[], bool],
    chosen: Callable[[Sequence[str]], Container[str]],
) -> Iterator[tuple[str, Iterator[list[object]]]]:
    """The same for an XLS or ODS file, every row decoded."""
    book = open_book(path.read_bytes())
    assert book is not None  # `is_book` said so
    titles, found = book
    wanted = chosen(titles)

    def timed(rows: Iterator[list[object]]) -> Iterator[list[object]]:
        for number, row in enumerate(rows):
            if number % 256 == 0 and expired():
                return
            yield row

    for title, rows in found:
        if title in wanted:
            yield title, timed(rows)


def sheets(
    path: Path,
    query: Query,
    skip: Callable[[frozenset[str]], bool],
    expired: Callable[[], bool],
    bound: Callable[[], Sequence[int]] = _no_columns,
    excluded: Callable[[Sequence[object]], bool] = _never,
    chosen: Callable[[Sequence[str]], Container[str]] = tuple,
) -> Iterator[tuple[str, Iterator[list[object]]]]:
    """Each sheet `chosen` keeps of the workbook's titles, with its rows."""
    if is_book(path):
        yield from _book_sheets(path, expired, chosen)
        return
    with ZipFile(path) as archive:
        members = archive.infolist()
        if (
            len(members) > 4096
            or sum(m.file_size for m in members) > MAX_EXPANDED
            or sum(m.file_size for m in members if not m.filename.startswith("xl/worksheets/"))
            > 16 * 1024**2
        ):
            raise ValueError("Workbook exceeds expanded size limit")
    with path.open("rb") as stream:
        book = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
        try:
            wanted = chosen([sheet.title for sheet in book.worksheets])
            for sheet in book.worksheets:
                if sheet.title not in wanted:
                    continue
                yield sheet.title, _rows(sheet, query, skip, expired, bound, excluded)
        finally:
            book.close()
