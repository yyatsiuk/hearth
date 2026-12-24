"""A first table reply holds what was asked: the year, the sheet, the values, the group."""

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from openpyxl import Workbook

from hearth.engine.table.scan import scan


def _csv(path: Path, header: str, rows: Sequence[str]) -> Path:
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def _book(path: Path, sheets: Mapping[str, Sequence[Sequence[object]]]) -> Path:
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(list(row))
    book.save(path)
    return path


def test_a_year_written_as_a_float_is_the_year_and_no_other_number(tmp_path: Path) -> None:
    rows = [f"Alder,{year},{n}" for n, year in enumerate(("2021.0", "2022.0", "2023.0"), 1)]
    path = _csv(tmp_path / "a.csv", "Place,Year,Tonnes", [*rows, "Alder,20230.0,4", "Alder,,5"])
    text = scan(path, "Alder 2023", 2400)
    assert "Rows: 1 matched" in text and "| Alder | 2023.0 | 3 |" in text


@pytest.mark.parametrize("cell", ["{0}-0{1}-01", "{0}-0{1}", "{0}-0{1}-01 00:00:00"])
def test_a_year_selects_the_rows_dated_in_it(tmp_path: Path, cell: str) -> None:
    rows = [f"{cell.format(y, m)},North,{y}{m}" for y in (2022, 2023) for m in (1, 2, 3)]
    path = _csv(tmp_path / "a.csv", "month,line,delays", rows)
    text = scan(path, "North 2023", 2400)
    assert "Rows: 3 matched" in text and "20231" in text and "20221" not in text
    assert "Matched by date: 2023 in month." in text
    assert "Rows: 3 matched" in scan(path, "North month 2023", 2400)


def test_a_range_of_months_selects_every_month_in_it(tmp_path: Path) -> None:
    rows = [f"2023-{m:02d}-01,North,{m}" for m in range(1, 13)]
    path = _csv(tmp_path / "a.csv", "month,line,delays", rows)
    assert "Rows: 4 matched" in scan(path, "North 2023-02 to 2023-05", 2400)


def test_a_year_column_still_decides_over_a_date_column(tmp_path: Path) -> None:
    rows = ["2022,2023-01-05,North,1", "2023,2024-01-05,North,2"]
    path = _csv(tmp_path / "a.csv", "Year,Published,Line,Delays", rows)
    text = scan(path, "North 2023", 2400)
    assert "Rows: 1 matched" in text and "2024-01-05" in text


def test_a_named_sheet_is_searched_alone_and_the_reply_says_so(tmp_path: Path) -> None:
    header = ("Country", 2021, 2022)
    sheets = {
        title: [header, ("Norland", n, n + 1), ("Sudland", n + 2, n + 3)]
        for n, title in ((10, "Constant prices"), (20, "Current prices"), (30, "Share of output"))
    }
    path = _book(tmp_path / "a.xlsx", sheets)
    text = scan(path, "Norland Current prices 2022", 2400)
    assert "Rows: 1 matched" in text and "21" in text and "31" not in text
    assert "Only sheet Current prices, as asked; 2 not searched." in text


def test_a_named_sheet_without_the_row_falls_back_to_every_sheet(tmp_path: Path) -> None:
    header = ("Country", 2021, 2022)
    path = _book(
        tmp_path / "a.xlsx",
        {
            "Constant prices": [header, ("Norland", 10, 11)],
            "Current prices": [header, ("Sudland", 20, 21)],
        },
    )
    text = scan(path, "Norland Current prices 2022", 2400)
    assert "Rows: 1 matched" in text and "11" in text


def test_matched_rows_carry_their_values_when_no_measure_is_named(tmp_path: Path) -> None:
    rows = [f"North,Site {n},{n}.5,{n}.7" for n in range(20)]
    path = _csv(tmp_path / "a.csv", "Region,Site,Rain,Snow", rows)
    text = scan(path, "North", 2400)
    assert "| North | Site 7 | 7.5 | 7.7 |" in text


def test_parts_of_a_header_above_repeated_labels_name_the_columns(tmp_path: Path) -> None:
    path = _book(
        tmp_path / "a.xlsx",
        {
            "Pupils": [
                ("Pupils by origin",),
                ("", "Total", "", "Origin", "", "", ""),
                ("", "", "", "Coast", "", "Hill", ""),
                ("Town", "Number", "Percent", "Number", "Percent", "Number", "Percent"),
                *((f"Town {n}", 100, 100, 60 + n, 60 + n, 40 - n, 40 - n) for n in range(5)),
            ]
        },
    )
    text = scan(path, "Town 3 Hill", 2400)
    assert "Origin Hill Number" in text and "37" in text


def test_a_year_no_matched_row_is_dated_in_is_said(tmp_path: Path) -> None:
    rows = [f"{year}-01-01,North,{year % 7}" for year in (2021, 2022)]
    text = scan(_csv(tmp_path / "a.csv", "month,line,delays", rows), "North 2020", 2400)
    assert "2020" in text.partition("|")[0]


def test_the_sentence_on_an_absent_year_never_costs_a_row(tmp_path: Path) -> None:
    rows = [f"{2021 + n % 2}-01-01,North,{n:04d}" for n in range(300)]
    path = _csv(tmp_path / "a.csv", "month,line,delays", rows)
    said = 0
    for limit in range(1200, 1240):  # every remainder of a row's length
        plain, asked = (scan(path, query, limit) for query in ("North", "North 2020"))
        assert len(asked) <= limit and asked.count("\n| 20") >= plain.count("\n| 20")
        said += "dated 2020." in asked
    assert said > 20
