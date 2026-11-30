"""Stream worksheet rows, decoding cells with the workbook's own styles and shared strings."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from zipfile import ZipFile

from lxml import etree
from openpyxl import load_workbook
from openpyxl.worksheet._reader import WorkSheetParser

from hearth.engine.table_header import LOOKAHEAD
from hearth.engine.table_query import Query

MAX_WIDTH = 16384
MAX_EXPANDED = 768 * 1024**2
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_TYPED = etree.XPath("./s:c[@t and @t!='n']", namespaces={"s": _NS})


def _rows(
    sheet: Any, query: Query, best: Callable[[], int], expired: Callable[[], bool]
) -> Iterator[list[object]]:
    book = sheet.parent
    shared = {
        str(i): match
        for i, text in enumerate(sheet._shared_strings)
        if text and (match := query.label(text)[0])
    }
    nonempty = 0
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
            # Text labels rank before incidental numbers. Once a label has matched,
            # skip decoding a wide numeric row if its text cells cannot tie that score. The
            # rows the header is chosen from are always decoded: a later sheet skipped its
            # header row after an earlier sheet's match (WPP2024's second sheet, 2026-11-30).
            required = best() if n >= LOOKAHEAD and nonempty >= 2 else 0
            if not required or _could_match(row, shared, required):
                _, cells = parser.parse_row(row)
                width = max((cell["column"] for cell in cells), default=0)
                if width > MAX_WIDTH:
                    raise ValueError("Invalid worksheet column")
                values: list[object] = [None] * width
                for cell in cells:
                    values[cell["column"] - 1] = cell["value"]
                nonempty += any(v is not None and v != "" for v in values)
                yield values
            row.clear()
            while row.getprevious() is not None:
                del row.getparent()[0]


def _could_match(row: Any, shared: dict[str, str], required: int) -> bool:
    labels = set()
    for cell in _TYPED(row):
        # Inline and formula strings need the regular decoder, including rich text.
        if cell.get("t") in {"inlineStr", "str", "e"}:
            return True
        if cell.get("t") == "s" and (label := shared.get(cell.findtext(f"{{{_NS}}}v", ""))):
            labels.update(label.split())
    return len(labels) >= required


def sheets(
    path: Path, query: Query, best: Callable[[], int], expired: Callable[[], bool]
) -> Iterator[tuple[str, Iterator[list[object]]]]:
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
            for sheet in book.worksheets:
                yield sheet.title, _rows(sheet, query, best, expired)
        finally:
            book.close()
