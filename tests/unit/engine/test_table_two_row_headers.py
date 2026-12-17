"""A header written in two rows keeps both labels; a data row is never taken for one."""

import csv
import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from openpyxl import Workbook

from hearth.engine.table.export import export_rows
from hearth.engine.table.header import split_header
from hearth.engine.table.preview import preview
from hearth.engine.table.scan import scan
from tests.unit.engine.test_table_headers_and_archives import _shared_strings

_GROUP = "Estimate (as of July 1)"
_YEARS = [2020, 2021, 2022, 2023]
_PLACES = ["Alder Falls", "Birchmoor", "Cedarton", "Dunmere", "Elmwood"]


def _data(count: int = 20) -> list[list[object]]:
    return [
        [n, f"{_PLACES[n % 5]} city, Territory {n}", 5000 - n, *(9000 - n + y for y in range(4))]
        for n in range(1, count + 1)
    ]


def _stacked(path: Path) -> Path:
    """Titles, a header whose group label spans four columns, a row of years, then the data."""
    book = Workbook()
    sheet = book.active
    sheet.append(["Annual Estimates for Invented Places"])
    sheet.append(["Source: invented"])
    sheet.append([])
    sheet.append(["Rank", "Place", "Base", _GROUP, None, None, None])
    sheet.append([None, None, None, *_YEARS])
    sheet.merge_cells("D4:G4")
    for row in _data():
        sheet.append(row)
    book.save(path)
    return _shared_strings(path)


def test_the_second_header_row_joins_the_first(tmp_path: Path) -> None:
    text = scan(_stacked(tmp_path / "places.xlsx"), "Rank 7", 2400)
    assert "Rows: 1 matched" in text
    assert f"| Rank | Place | Base | {_GROUP} 2020 |" in text
    assert "| 7 | Cedarton city, Territory 7 | 4993 | 8993 |" in text


def test_a_year_of_the_second_row_selects_its_column_labelled(tmp_path: Path) -> None:
    text = scan(_stacked(tmp_path / "places.xlsx"), "Alder 2023", 2400)
    assert f"{_GROUP} 2023" in text and f"{_GROUP} 2020" not in text
    assert "| 5 | Alder Falls city, Territory 5 | 8998 |" in text
    assert "| 2020 |" not in text and "Rows: 4 matched" in text


def test_the_second_row_is_not_a_data_row(tmp_path: Path) -> None:
    path = _stacked(tmp_path / "places.xlsx")
    text = scan(path, "Place", 20_000)
    # Twenty places, each one row: the years row would be a twenty-first.
    assert "Rows: 20 matched" in text
    assert "| 2021 | 2022 |" not in text
    target = tmp_path / "all.csv"
    export_rows(path, "", "utf-8-sig", None, str(target), "csv")
    lines = list(csv.reader(target.read_text(encoding="utf-8").splitlines()))
    assert lines[0] == ["Rank", "Place", "Base", *(f"{_GROUP} {y}" for y in _YEARS)]
    assert lines[1][0] == "1" and len(lines) == 21


def test_the_preview_names_every_labelled_column(tmp_path: Path) -> None:
    text = preview(_stacked(tmp_path / "places.xlsx"), 3000)
    assert f"{_GROUP} 2020, {_GROUP} 2021, {_GROUP} 2022, {_GROUP} 2023" in text


def test_a_blank_group_cell_leaves_the_second_row_alone(tmp_path: Path) -> None:
    book = Workbook()
    sheet = book.active
    sheet.append(["Rank", "Place", None, None])
    sheet.append([None, None, 2022, 2023])
    for n in range(1, 11):
        sheet.append([n, f"{_PLACES[n % 5]} city", 10 * n, 11 * n])
    book.save(tmp_path / "blank.xlsx")
    text = scan(tmp_path / "blank.xlsx", "Alder 2023", 2400)
    # The years name their columns as a plain year header does: one Year and Value line each.
    assert (
        "| Rank | Place | Year | Value |" in text and "| 5 | Alder Falls city | 2023 | 55 |" in text
    )
    assert "2022" not in text


def _csv(rows: list[list[object]]) -> Iterator[list[object]]:
    return iter(rows)


def test_the_same_header_in_a_csv_joins_too(tmp_path: Path) -> None:
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerows([["Rank", "Place", _GROUP, "", ""], ["", "", "2022", "2023", "2024"]])
    writer.writerows([[n, f"{_PLACES[n % 5]} city", n, n + 1, n + 2] for n in range(1, 11)])
    path = tmp_path / "places.csv"
    path.write_text(stream.getvalue(), encoding="utf-8")
    text = scan(path, "Alder 2023", 2400)
    assert f"{_GROUP} 2023" in text and "| 5 | Alder Falls city | 6 |" in text


def test_split_header_names_and_rest() -> None:
    rows = _csv(
        [
            ["Rank", "Place", _GROUP, None, None],
            [None, None, "Male", "Female", "Total"],
            [1, "Alder", 3, 4, 7],
            [2, "Birch", 5, 6, 11],
        ]
    )
    header, rest = split_header(rows)
    assert list(header) == [
        "Rank",
        "Place",
        f"{_GROUP} Male",
        f"{_GROUP} Female",
        f"{_GROUP} Total",
    ]
    assert list(next(rest)) == [1, "Alder", 3, 4, 7]


@pytest.mark.parametrize(
    "rows",
    [
        # A data row whose first cells are blank: numbers under a spanned header are data.
        [["Region", "Total", None, None], [None, 10, 20, 30], ["East", 1, 2, 3], ["West", 4, 5, 6]],
        # Cells under a single header are filled: it is a row of data.
        [["Name", "Qty", "Note"], [None, 5, "x"], ["Bob", 6, "y"], ["Cy", 7, "z"]],
        [["Name", "Qty", "Note"], ["Al", 5, "x"], ["Bob", 6, "y"]],
        # The rows after it leave the same cells empty: it labels nothing.
        [["Key", "Group", None], [None, "Low", "High"], [None, 1, 2], [None, 3, 4]],
        # A group label whose second row names only part of its columns.
        [["Key", "Group", None, None], [None, "Low", "High", None], ["a", 1, 2, 3], ["b", 4, 5, 6]],
        # The second row repeats a label inside one group.
        [["Key", "Group", None], [None, "Low", "Low"], ["a", 1, 2], ["b", 3, 4]],
        # The row below is blank.
        [["Key", "Group", None], [None, None, None], ["a", "x", "y"], ["b", "z", "w"]],
    ],
)
def test_a_data_row_is_never_taken_for_a_second_header_row(rows: list[list[object]]) -> None:
    header, rest = split_header(_csv(rows))
    assert list(header) == rows[0]
    assert [list(row) for row in rest] == rows[1:]
