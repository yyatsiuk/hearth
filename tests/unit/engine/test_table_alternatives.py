"""Several names of one column are alternatives; names of different columns must all hold."""

from pathlib import Path

import pytest
from openpyxl import Workbook

from hearth.engine.table.scan import scan
from tests.unit.engine.test_table_headers_and_archives import _shared_strings

_HEADER = ["Area Code", "Area", "Item", "Element", "Year", "Unit", "Value"]
# A FAOSTAT-shaped long table. Filler rows come first so the targets lie past the rows
# the header is chosen from, where the workbook reader skips rows by their shared strings.
_ROWS = [
    *[[4, "Afghanistan", "Barley", "Production", 1990 + n, "t", 1000 + n] for n in range(70)],
    [100, "India", "Wheat", "Production", 2021, "t", 109590000],
    [100, "India", "Wheat", "Production", 2022, "t", 107742070],
    [100, "India", "Wheat", "Area harvested", 2022, "ha", 31125000],
    [100, "India", "Beer of barley, malted", "Production", 2022, "t", 2551700],
    [100, "India", "Rice", "Production", 2022, "t", 196245700],
    [185, "Russian Federation", "Wheat", "Production", 2021, "t", 76057258],
    [185, "Russian Federation", "Wheat", "Production", 2022, "t", 104233944],
    [185, "Russian Federation", "Butter of cow milk", "Production", 2022, "t", 314202],
    [231, "United States of America", "Wheat", "Production", 2022, "t", 44897830],
    [
        229,
        "United Kingdom of Great Britain and Northern Ireland",
        "Wheat",
        "Production",
        2022,
        "t",
        15540000,
    ],
    [5203, "Northern America", "Wheat", "Production", 2022, "t", 79329830],
    [351, "China", "Wheat", "Production", 2022, "t", 137726000],
    [41, "China, mainland", "Wheat", "Production", 2022, "t", 137720000],
    [96, "China, Hong Kong SAR", "Wheat", "Production", 2022, "t", 1],
    [33, "Canada", "Wheat", "Production", 2022, "t", 34334000],
]
_INDIA, _RUSSIA, _USA = "107742070", "104233944", "44897830"
_ALL = {
    "107742070",
    "104233944",
    "44897830",
    "109590000",
    "31125000",
    "2551700",
    "196245700",
    "76057258",
    "314202",
    "15540000",
    "79329830",
    "137726000",
    "137720000",
    "34334000",
}


@pytest.fixture(params=["csv", "xlsx"])
def table(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    if request.param == "csv":
        path = tmp_path / "production.csv"
        lines = [_HEADER, *_ROWS]
        path.write_text(
            "".join(",".join(f'"{cell}"' for cell in row) + "\n" for row in lines), encoding="utf-8"
        )
        return path
    path = tmp_path / "production.xlsx"
    book = Workbook()
    for row in (_HEADER, *_ROWS):
        book.active.append(row)
    book.save(path)
    return _shared_strings(path)


def _values(text: str) -> set[str]:
    return {value for value in _ALL if f"| {value} |" in text}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        # One-word and multi-word names of one column, without commas.
        ("India Russian Federation Wheat Production 2022", {_INDIA, _RUSSIA}),
        (
            "India Russian Federation United States of America Wheat Production 2022",
            {_INDIA, _RUSSIA, _USA},
        ),
        ("United States of America India Wheat Production 2022", {_INDIA, _USA}),
        # The same with commas, which make each name a part of the question.
        (
            "India, Russian Federation, United States of America: Wheat, Production, 2022",
            {_INDIA, _RUSSIA, _USA},
        ),
        ("India, Russian Federation, Wheat Production 2022", {_INDIA, _RUSSIA}),
    ],
)
def test_names_of_one_column_are_alternatives(table: Path, query: str, expected: set[str]) -> None:
    text = scan(table, query, 2400)
    assert f"Rows: {len(expected)} matched" in text
    assert _values(text) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("India Wheat Production 2022", {_INDIA}),
        # A single multi-word name keeps only its own row: not the United Kingdom, not
        # Northern America, though each holds one of its words.
        ("Russian Federation Wheat Production 2022", {_RUSSIA}),
        ("United States of America Wheat Production 2022", {_USA}),
        # A name that begins another: the exact label wins, and the longer name selects its own.
        ("China Wheat Production 2022", {"137726000"}),
        ("China, mainland Wheat Production 2022", {"137720000"}),
        ("China mainland Wheat Production 2022", {"137720000"}),
    ],
)
def test_one_name_keeps_its_own_rows(table: Path, query: str, expected: set[str]) -> None:
    text = scan(table, query, 2400)
    assert "Rows: 1 matched" in text
    assert _values(text) == expected
