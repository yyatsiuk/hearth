"""A saved .csv must not turn a text cell from a third-party file into a spreadsheet formula."""

import csv
from pathlib import Path

import pytest

from hearth.engine.table.export import export_rows

ROWS = [
    ["name", "note"],
    ["a", '=HYPERLINK("http://evil.example","click")'],
    ["b", "+1+1"],
    ["c", "-2+3"],
    ["d", "@SUM(1,1)"],
    ["e", "-5"],
    ["f", "+7.5"],
    ["g", "-1,234.50"],
    ["h", "plain = text"],
    ["i", "1e3"],
]


def _source(tmp_path: Path) -> Path:
    path = tmp_path / "source.csv"
    with path.open("w", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerows(ROWS)
    return path


def _saved(tmp_path: Path, fmt: str) -> str:
    target = tmp_path / f"saved.{fmt}"
    export_rows(_source(tmp_path), "", "utf-8", None, str(target), fmt)
    return target.read_text(encoding="utf-8")


def test_formula_cells_get_the_prefix_quote_in_csv(tmp_path: Path) -> None:
    rows = list(csv.reader(_saved(tmp_path, "csv").splitlines()))
    notes = {row[0]: row[1] for row in rows[1:]}
    assert notes["a"] == '\'=HYPERLINK("http://evil.example","click")'
    assert notes["b"] == "'+1+1" and notes["c"] == "'-2+3" and notes["d"] == "'@SUM(1,1)"


@pytest.mark.parametrize(("key", "value"), [("e", "-5"), ("f", "+7.5"), ("g", "-1,234.50")])
def test_signed_numbers_stay_numbers(tmp_path: Path, key: str, value: str) -> None:
    rows = list(csv.reader(_saved(tmp_path, "csv").splitlines()))
    assert {row[0]: row[1] for row in rows[1:]}[key] == value


def test_ordinary_text_is_unchanged_and_markdown_is_not_quoted(tmp_path: Path) -> None:
    rows = list(csv.reader(_saved(tmp_path, "csv").splitlines()))
    notes = {row[0]: row[1] for row in rows[1:]}
    assert notes["h"] == "plain = text" and notes["i"] == "1e3"
    markdown = _saved(tmp_path, "md")
    assert "| a | =HYPERLINK" in markdown and "'=" not in markdown
