"""A save writes the source rows a query matched, however the reply drew them."""

import csv
import json
from pathlib import Path

import pytest
from openpyxl import Workbook

from hearth.engine.table import export
from hearth.engine.table.export import export_rows
from hearth.engine.table.saved import saved_summary


def _save(path: Path, query: str, tmp_path: Path) -> tuple[dict[str, object], list[list[str]]]:
    target = tmp_path / "saved.csv"
    counts = json.loads(export_rows(path, query, "utf-8", None, str(target), "csv"))
    with target.open(newline="", encoding="utf-8") as stream:
        return counts, list(csv.reader(stream))


def test_a_year_the_question_asks_for_still_saves_its_source_row(tmp_path: Path) -> None:
    # "North 2023" is drawn as one Year / Value line, with no whole row to hand a save: the
    # save wrote nothing and said it stopped at 20,000 rows.
    path = tmp_path / "years.csv"
    path.write_text("Region,2022,2023,2024\nNorth,20,80,90\nSouth,2,8,9\n", encoding="utf-8")
    counts, rows = _save(path, "North 2023", tmp_path)
    assert rows == [["Region", "2022", "2023", "2024"], ["North", "20", "80", "90"]]
    assert counts["rows"] == 1 and counts["matched"] == 1 and counts["stopped"] == ""
    assert "PARTIAL" not in saved_summary(counts)
    counts, rows = _save(path, "North South 2023", tmp_path)
    assert [row[0] for row in rows] == ["Region", "North", "South"] and counts["stopped"] == ""


def test_a_year_column_of_a_workbook_saves_its_source_row(tmp_path: Path) -> None:
    book = Workbook()
    sheet = book.active
    for row in (["Region", 2022, 2023], ["North", 20, 80], ["South", 2, 8]):
        sheet.append(row)
    path = tmp_path / "years.xlsx"
    book.save(path)
    counts, rows = _save(path, "South 2022", tmp_path)
    assert rows == [["Region", "2022", "2023"], ["South", "2", "8"]]
    assert counts["rows"] == 1 and counts["stopped"] == ""


def test_the_row_cap_is_said_only_when_rows_were_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "counts.csv"
    path.write_text(
        "id,kind,score\n" + "".join(f"A{i},amber,{i}\n" for i in range(5)), encoding="utf-8"
    )
    monkeypatch.setattr(export, "EXPORT_ROWS", 5)
    counts, rows = _save(path, "amber score", tmp_path)
    assert counts["rows"] == 5 and counts["stopped"] == "" and len(rows) == 6
    monkeypatch.setattr(export, "EXPORT_ROWS", 3)
    counts, rows = _save(path, "amber score", tmp_path)
    assert counts["rows"] == 3 and counts["matched"] == 5
    assert counts["stopped"] == "3 rows, the most a save of matched rows holds"
    assert "PARTIAL: the save stopped at 3 rows" in saved_summary(counts)


def test_a_count_cut_short_by_the_scan_is_a_lower_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A column named with no row words matches every row; the scan stops after the cap.
    path = tmp_path / "counts.csv"
    path.write_text("id,score\n" + "".join(f"A{i},{i}\n" for i in range(8)), encoding="utf-8")
    monkeypatch.setattr(export, "EXPORT_ROWS", 3)
    counts, _ = _save(path, "score", tmp_path)
    assert counts["matched_exact"] is False
    assert "the query matched at least " in saved_summary(counts)


def test_a_workbook_date_is_saved_as_a_date_and_a_blank_as_empty(tmp_path: Path) -> None:
    from datetime import datetime  # noqa: PLC0415

    book = Workbook()
    sheet = book.active
    for row in (["Day", "Note", "Count"], [datetime(2024, 3, 5), None, 7]):
        sheet.append(row)
    path = tmp_path / "days.xlsx"
    book.save(path)
    _, rows = _save(path, "", tmp_path)
    assert rows == [["Day", "Note", "Count"], ["2024-03-05", "", "7"]]
