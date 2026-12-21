"""A bound XLSX sheet decodes only the bound cells of a row that cannot answer.

Decoding all of a wide numeric row cost 4 µs a cell, and every row of the sheet is matched
against the question's bindings ("COUNTY_FIPS_CODE 6081 STUDYYEAR 2022"), so a row that holds
none of them is ruled out from its bound cells alone. The reply must not change.
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest
from openpyxl import Workbook
from openpyxl.worksheet._reader import WorkSheetParser

from hearth.engine.table.header import LOOKAHEAD
from hearth.engine.table.scan import scan
from hearth.engine.table.selection import Selection

_ROWS = 200
_MEASURES = 40


def _row(n: int) -> list[Any]:
    county, year = 6001 + 20 * (n % 5), 2020 + n % 3
    return [county, year, *(n * 0.5 + c for c in range(_MEASURES))]


def _workbook(path: Path, edit: Callable[[Any], None] = lambda sheet: None) -> Path:
    book = Workbook()
    sheet = book.active
    sheet.append(["COUNTY_FIPS_CODE", "STUDYYEAR", *(f"M{c}" for c in range(_MEASURES))])
    for n in range(_ROWS):
        sheet.append(_row(n))
    edit(sheet)
    book.save(path)
    return path


def _without_prefilter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Selection, "bound_columns", lambda self: (), raising=False)


def test_a_row_without_the_bound_values_is_not_decoded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoded = 0
    parse_row = WorkSheetParser.parse_row

    def counting(self: WorkSheetParser, row: Any) -> Any:
        nonlocal decoded
        decoded += 1
        return parse_row(self, row)

    monkeypatch.setattr(WorkSheetParser, "parse_row", counting)
    path = _workbook(tmp_path / "wide.xlsx")
    text = scan(path, "COUNTY_FIPS_CODE 6081 STUDYYEAR 2022 M3", 4000)
    # Rows 14, 29, ... hold both values.
    assert "Rows: 13 matched" in text
    assert decoded <= LOOKAHEAD + 13 + 1, decoded


_QUERIES = (
    "COUNTY_FIPS_CODE 6081 STUDYYEAR 2022 M3",
    "COUNTY_FIPS_CODE 6081 6041 STUDYYEAR 2021 M3 M7",
    "COUNTY_FIPS_CODE 6081 STUDYYEAR 2022 M3 in file order",
    # No row holds the year: the reply names the binding that none held, and the one some did.
    "COUNTY_FIPS_CODE 6081 STUDYYEAR 2031 M3",
    "COUNTY_FIPS_CODE 7 STUDYYEAR 2022 M3",
)


@pytest.mark.parametrize("query", _QUERIES)
def test_the_reply_is_the_same_with_and_without_the_prefilter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    path = _workbook(tmp_path / "wide.xlsx")
    fast = scan(path, query, 4000)
    _without_prefilter(monkeypatch)
    assert fast == scan(path, query, 4000)


def _awkward(sheet: Any) -> None:
    """Cells a bound column's raw text would misread."""
    sheet["A80"] = None  # a blank key cell
    sheet["B81"] = "2022"  # the year as text
    sheet["A82"] = 6081.0  # a float that is a whole number
    sheet["B83"] = "=2000+22"  # a formula with no stored result
    sheet["A84"] = datetime(2022, 1, 1)  # a date-styled cell holds no number
    sheet["A85"] = "6081"  # a code written as text
    sheet["C90"] = "=A90+B90"  # an unsaved formula outside the bound columns
    sheet["AB91"] = None
    for row in (14, 29, 44, 59, 74, 89, 104):
        sheet[f"A{row + 2}"] = 6081
        sheet[f"B{row + 2}"] = 2022


@pytest.mark.parametrize("query", _QUERIES[:3])
def test_awkward_key_cells_read_as_a_full_decode_reads_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    path = _workbook(tmp_path / "awkward.xlsx", _awkward)
    fast = scan(path, query, 4000)
    _without_prefilter(monkeypatch)
    assert fast == scan(path, query, 4000)


def test_a_text_binding_on_a_shared_string_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def label(sheet: Any) -> None:
        sheet.cell(row=1, column=_MEASURES + 3, value="CNTY")
        for n in range(_ROWS):
            sheet.cell(row=n + 2, column=_MEASURES + 3, value="QZ" if n % 7 == 0 else "QY")

    path = _workbook(tmp_path / "text.xlsx", label)
    query = "STUDYYEAR 2022 CNTY QZ M3"
    fast = scan(path, query, 4000)
    _without_prefilter(monkeypatch)
    assert fast == scan(path, query, 4000)
    assert "Rows: " in fast


def test_a_column_past_the_last_the_sheet_may_have_still_fails_the_read(tmp_path: Path) -> None:
    def far(sheet: Any) -> None:
        sheet["XFE100"] = 1  # one column past Excel's last

    path = _workbook(tmp_path / "far.xlsx", far)
    with pytest.raises(ValueError, match="Invalid worksheet column"):
        scan(path, "COUNTY_FIPS_CODE 6081 STUDYYEAR 2022 M3", 4000)


def test_a_repeated_key_after_other_cells_still_replaces_the_earlier_value(tmp_path: Path) -> None:
    source = _workbook(tmp_path / "wide.xlsx")
    path = tmp_path / "duplicate.xlsx"
    # A later copy of column A is authoritative even if it appears after column C.
    with ZipFile(source) as src, ZipFile(path, "w") as out:
        for name in src.namelist():
            data = src.read(name)
            if name == "xl/worksheets/sheet1.xml":
                end = data.index(b"</row>", data.index(b'<row r="102"'))
                data = data[:end] + b'<c r="A102" t="n"><v>9999</v></c>' + data[end:]
            out.writestr(name, data)
    assert "Rows: 1 matched" in scan(path, "COUNTY_FIPS_CODE 9999 M3", 4000)


def test_a_series_sheet_never_inherits_the_previous_sheets_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def series(sheet: Any) -> None:
        other = sheet.parent.create_sheet("series")
        other.append(["Title"])
        other.append(["Date", "Value"])
        for n in range(120):
            other.append([f"D{n:03}", 1000 + n])

    path = _workbook(tmp_path / "series.xlsx", series)
    query = "COUNTY_FIPS_CODE 6081 STUDYYEAR 2022 M3 Value D063 D064 D065 D066"
    fast = scan(path, query, 6000)
    _without_prefilter(monkeypatch)
    reference = scan(path, query, 6000)
    assert "D066" in reference
    assert fast == reference
