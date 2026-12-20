"""A formula cell whose result the file never stored is shown, marked, and counted.

openpyxl, Apache POI and other writers store a formula and leave its result empty; Excel stores
both. hearth reads saved results only and never calculates, so an empty result used to read as
a blank: the cell vanished, and a row of such cells (a totals row) vanished with it.
"""

import csv
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from openpyxl import Workbook

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.table.export import export_rows
from hearth.engine.table.preview import preview
from hearth.engine.table.saved import saved_summary
from hearth.engine.table.scan import scan

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SHEET = "xl/worksheets/sheet1.xml"


def _totals() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.append(["Region", "Sold", "Refunded", "Net"])
    sheet.append(["North", 23, 5, "=B2-C2"])
    sheet.append(["South", 12, 4, 8])
    sheet.append([None, "=SUM(B2:B3)", "=SUM(C2:C3)", "=SUM(D2:D3)"])
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def _edited(body: bytes, *swaps: tuple[str, str]) -> bytes:
    """The same workbook with its worksheet XML changed, as another writer would have it."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(body)) as source, zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == SHEET:
                text = data.decode()
                for old, new in swaps:
                    assert old in text, old
                    text = text.replace(old, new)
                data = text.encode()
            target.writestr(info, data)
    return out.getvalue()


def _document(body: bytes):
    raw = RawResource(
        "https://files.example/totals",
        "https://files.example/totals",
        200,
        {"content-type": XLSX},
        body,
        datetime.now(UTC),
    )
    doc = from_raw(raw)
    assert doc is not None and doc.ok, doc
    return doc


def _file(tmp_path: Path, body: bytes) -> Path:
    path = tmp_path / "totals.xlsx"
    path.write_bytes(body)
    return path


def test_the_preview_keeps_a_row_of_unsaved_formulas_and_counts_what_it_shows() -> None:
    markdown = _document(_totals()).markdown
    assert "## Sheet: Sheet (4 rows x 4 columns)" in markdown
    assert "| North | 23 | 5 | [no saved result: =B2-C2] |" in markdown
    assert "| South | 12 | 4 | 8 |" in markdown
    assert (
        "|  | [no saved result: =SUM(B2:B3)] | [no saved result: =SUM(C2:C3)] | "
        "[no saved result: =SUM(D2:D3)] |"
    ) in markdown
    # The heading counts four rows and the table shows four.
    table = [line for line in markdown.splitlines() if line.startswith("| ")]
    assert len(table) == 4
    assert "4 formula cells shown have no saved result" in markdown
    assert "does not calculate formulas" in markdown


def test_a_stored_result_is_shown_and_an_empty_text_result_is_not_a_missing_one() -> None:
    body = _edited(
        _totals(),
        ("<f>B2-C2</f><v></v>", "<f>B2-C2</f><v>18</v>"),
        (
            '<c r="B4"><f>SUM(B2:B3)</f><v></v></c>',
            '<c r="B4" t="str"><f>SUM(B2:B3)</f><v></v></c>',
        ),
    )
    markdown = _document(body).markdown
    assert "| North | 23 | 5 | 18 |" in markdown
    assert "SUM(B2:B3)" not in markdown  # a formula that stored the empty text has its result
    assert "2 formula cells shown have no saved result" in markdown


def test_a_workbook_whose_results_are_all_stored_says_nothing_of_formulas() -> None:
    body = _edited(
        _totals(),
        ("<f>B2-C2</f><v></v>", "<f>B2-C2</f><v>18</v>"),
        ("<f>SUM(B2:B3)</f><v></v>", "<f>SUM(B2:B3)</f><v>35</v>"),
        ("<f>SUM(C2:C3)</f><v></v>", "<f>SUM(C2:C3)</f><v>9</v>"),
        ("<f>SUM(D2:D3)</f><v></v>", "<f>SUM(D2:D3)</f><v>26</v>"),
    )
    markdown = _document(body).markdown
    assert "| 35 | 9 | 26 |" in markdown and "no saved result" not in markdown


def test_a_shared_formula_without_a_result_shows_its_own_formula() -> None:
    body = _edited(
        _totals(),
        ("<f>B2-C2</f><v></v>", '<f t="shared" ref="D2:D3" si="0">B2-C2</f><v></v>'),
        (
            '<c r="D3" t="n"><v>8</v></c>',
            '<c r="D3"><f t="shared" si="0"/><v></v></c>',
        ),
    )
    markdown = _document(body).markdown
    assert "[no saved result: =B2-C2]" in markdown and "[no saved result: =B3-C3]" in markdown


def test_trailing_blank_rows_are_said_not_hidden() -> None:
    book = Workbook()
    sheet = book.active
    sheet.append(["Item", "Count"])
    sheet.append(["Apple", 3])
    sheet.cell(row=9, column=1)  # a formatted but empty row stretches the declared size
    stream = io.BytesIO()
    book.save(stream)
    markdown = _document(stream.getvalue()).markdown
    table = [line for line in markdown.splitlines() if line.startswith("| ")]
    assert len(table) == 2 and "7 trailing blank rows are not shown" in markdown


def test_a_row_query_shows_the_marker_and_says_what_it_is(tmp_path: Path) -> None:
    text = scan(_file(tmp_path, _totals()), "North Net", 2400)
    assert "[no saved result: =B2-C2]" in text
    assert "1 formula cell shown has no saved result" in text
    assert len(text) <= 2400


def test_a_save_writes_every_row_and_counts_the_unsaved_results(tmp_path: Path) -> None:
    source = _file(tmp_path, _totals())
    target = tmp_path / "rows.csv"
    counts = json.loads(export_rows(source, "", "utf-8", None, str(target), "csv"))
    rows = list(csv.reader(target.read_text(encoding="utf-8").splitlines()))
    assert rows[0] == ["Region", "Sold", "Refunded", "Net"] and len(rows) == 4
    assert rows[1][3] == "[no saved result: =B2-C2]"
    assert rows[3] == ["", *[f"[no saved result: =SUM({c}2:{c}3)]" for c in "BCD"]]
    assert counts["rows"] == 3 and counts["unsaved"] == 4
    summary = saved_summary(counts)
    assert "4 formula cells have no saved result" in summary and "PARTIAL" not in summary


@pytest.mark.parametrize("fmt", ["csv", "text"])
def test_a_save_of_saved_results_reports_no_unsaved_cells(tmp_path: Path, fmt: str) -> None:
    body = _edited(_totals(), ("<f>B2-C2</f><v></v>", "<f>B2-C2</f><v>18</v>"))
    counts = json.loads(
        export_rows(_file(tmp_path, body), "North", "utf-8", None, str(tmp_path / "o"), fmt)
    )
    assert counts["unsaved"] == 0 and "formula" not in saved_summary(counts)


@pytest.mark.parametrize("limit", [2400, 420, 330, 260])
def test_a_reply_with_marks_stays_within_its_limit(tmp_path: Path, limit: int) -> None:
    text = scan(_file(tmp_path, _totals()), "Net", limit)
    assert len(text) <= limit
    # What the reply shows of the unsaved results, it explains; what it leaves out it counts.
    assert ("[no saved result: =" in text) == ("does not calculate formulas" in text)


def test_the_preview_of_a_large_workbook_marks_and_counts_the_cells_it_shows(
    tmp_path: Path,
) -> None:
    text = preview(_file(tmp_path, _totals()), 2400)
    assert "| North | 23 | 5 | [no saved result: =B2-C2] |" in text
    assert "4 formula cells shown have no saved result" in text
