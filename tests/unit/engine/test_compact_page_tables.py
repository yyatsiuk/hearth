"""HTML table geometry survives projection into a smaller Markdown table."""

from hearth.engine.adapters.common import html_markdown


def render(*rows: str) -> list[str]:
    body = "".join(f"<tr>{row}</tr>" for row in rows)
    return html_markdown(f"<table>{body}</table>", "").splitlines()


def test_shared_headings_units_and_equal_but_independent_figures() -> None:
    rows = render(
        '<th rowspan="2">Item</th><th colspan="7">Window</th>',
        '<th colspan="3">Early</th><th></th><th colspan="3">Late</th>',
        "<td>Cost</td><td>€</td><td>18</td><td></td><td></td><td>€</td><td>18</td><td></td>",
        '<td>Share</td><td colspan="2">6.5</td><td>%</td><td></td>'
        '<td colspan="2">9.0</td><td>%</td>',
        '<td>Count</td><td colspan="3"></td><td></td><td colspan="3">14</td>',
    )
    assert rows == [
        "| Item | Window (columns 2-3) |  |",
        "| --- | --- | --- |",
        "|  | Early | Late |",
        "| Cost | €18 | €18 |",
        "| Share | 6.5% | 9.0% |",
        "| Count |  | 14 |",
    ]


def test_staggered_spans_keep_every_overlapping_header_and_separate_unit() -> None:
    rows = render(
        '<th colspan="2">Upper</th><th>Lower</th><th>Unit</th><th>Reading</th>',
        '<td>7</td><td colspan="2">8</td><td>$</td><td>23</td>',
        "<td></td><td>7</td><td>7</td><td></td><td>12</td>",
    )
    assert rows == [
        "| Upper (columns 1-2) |  | Lower | Unit | Reading |",
        "| --- | --- | --- | --- | --- |",
        "| 7 | 8 (columns 2-3) |  | $ | 23 |",
        "|  | 7 | 7 |  | 12 |",
    ]


def test_unit_between_two_numbers_needs_evidence_of_which_one_it_qualifies() -> None:
    rows = render(
        "<th>Price</th><th></th><th>Count</th>",
        "<td>12</td><td>€</td><td>3</td>",
    )
    assert rows[-1] == "| 12 | € | 3 |"


def test_symbol_as_a_row_heading_identifies_a_count() -> None:
    rows = render(
        "<th></th><th>Payments</th>",
        '<th scope="row">€</th><td>17</td>',
        '<td role="rowheader">$</td><td>59</td>',
    )
    assert rows[-2:] == ["| € | 17 |", "| $ | 59 |"]


def test_rowspan_to_end_stops_at_the_next_row_group() -> None:
    page = (
        "<table><thead><tr><th>Group</th><th>Reading</th></tr></thead>"
        '<tbody><tr><td rowspan="0">North</td><td>5</td></tr>'
        "<tr><td>9</td></tr></tbody><tbody><tr><td>South</td><td>3</td></tr></tbody></table>"
    )
    assert html_markdown(page, "").splitlines()[2:] == [
        "| North | 5 |",
        "|  | 9 |",
        "| South | 3 |",
    ]
