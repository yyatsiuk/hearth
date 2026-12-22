"""A table shows everything the page put in it, not only what stands in a row's cells.

HTML allows only rows and cells there. A browser's parser moves anything else out in front of
the table, but a script can build such a table as it is, and the plain HTTP reader's parser
leaves it so: a form around a row's cells is common on older sites.
"""

import pytest

from tests.unit.engine.test_extraction import md, n
from tests.unit.engine.test_list_contents import _page

_ROW = "<tr><td>Share</td><td>9</td></tr>"
_TABLE = "| Rate | 4.2 |\n| --- | --- |\n| Share | 9 |"


@pytest.mark.parametrize("wrapper", ["form", "div", "x-row"])
def test_cells_inside_a_wrapper_are_cells(wrapper: str) -> None:
    cells = f"<{wrapper}><td>Rate</td><td>4.2</td></{wrapper}>"
    assert _TABLE in _page(f"<table><tr>{cells}</tr>{_ROW}</table>")


@pytest.mark.parametrize("section", ["{}", "<tbody>{}</tbody>"])
def test_cells_without_a_row_are_one_row(section: str) -> None:
    cells = "<td>Rate</td><td>4.2</td>"
    assert _TABLE in _page(f"<table>{section.format(cells + _ROW)}</table>")


@pytest.mark.parametrize(
    "inside",
    [
        "Kept inland.{}",
        "<p>Kept inland.</p>{}",
        "<tbody><p>Kept inland.</p>{}</tbody>",
        "<tr><p>Kept inland.</p><td>Rate</td><td>4.2</td></tr>",
    ],
)
def test_text_outside_the_cells_stands_before_the_table(inside: str) -> None:
    row = "<tr><td>Rate</td><td>4.2</td></tr>"
    markdown = _page(f"<table>{inside.format(row)}{_ROW}</table>")
    assert f"Kept inland.\n\n{_TABLE}" in markdown


def test_text_after_the_rows_stands_after_the_table() -> None:
    rows = (n("tr", "", n("td", a), n("td", b)) for a, b in (("Rate", "4.2"), ("Share", "9")))
    assert md(n("table", "", *rows, n("p", "Kept inland."))) == f"{_TABLE}\n\nKept inland."


def test_a_table_without_rows_is_its_text() -> None:
    assert "\n\nKept inland." in _page("<table><div>Kept inland.</div></table>")


def test_a_table_beside_the_rows_of_another_is_a_table_of_its_own() -> None:
    inner = "<table><tr><td>Fox</td><td>3</td></tr><tr><td>Wolf</td><td>5</td></tr></table>"
    rows = f"<tr><td>Rate</td><td>4.2</td></tr>{_ROW}"
    markdown = _page(f"<table>{rows}{inner}</table>")
    assert _TABLE in markdown
    assert "| Fox | 3 |\n| --- | --- |\n| Wolf | 5 |" in markdown


def test_a_second_caption_is_kept_as_text() -> None:
    captions = "<caption>Tides</caption><caption>Kept inland.</caption>"
    markdown = _page(f"<table>{captions}<tr><td>Rate</td><td>4.2</td></tr>{_ROW}</table>")
    assert f"Table: Tides\n\n{_TABLE}" in markdown
    assert "Kept inland." in markdown
