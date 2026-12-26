"""HTML table geometry survives projection into a smaller Markdown table."""

from dataclasses import replace

from hearth.engine.html import html_markdown
from hearth.engine.snapshot.page import Node
from tests.support.article_snapshot import BOX, el
from tests.unit.engine.test_drawn_tables import read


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
        "| Item | Window | Window |",
        "| --- | --- | --- |",
        "| Item | Early | Late |",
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
        "| Upper | Upper | Lower | Unit | Reading |",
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
        "| North | 9 |",
        "| South | 3 |",
    ]


def test_a_figure_spanning_rows_is_written_once_and_a_label_on_every_row() -> None:
    rows = render(
        "<th>Region</th><th>Site</th><th>Budget</th>",
        '<td rowspan="2">North</td><td>Pine</td><td rowspan="2">500</td>',
        "<td>Birch</td>",
    )
    assert rows[2:] == ["| North | Pine | 500 |", "| North | Birch |  |"]


def test_period_rows_over_an_empty_stub_become_the_column_headings() -> None:
    rows = render(
        "<td></td><td></td><td></td><td></td><td></td>",
        '<td></td><td colspan="4">Years ended</td>',
        "<td></td><td></td><td>June 30, 2031</td><td></td><td>June 30, 2030</td>",
        "<td>Sales</td><td>$</td><td>120</td><td>$</td><td>95</td>",
        "<td>Costs</td><td></td><td>80</td><td></td><td>70</td>",
    )
    assert rows == [
        "|  | Years ended / June 30, 2031 | Years ended / June 30, 2030 |",
        "| --- | --- | --- |",
        "| Sales | $120 | $95 |",
        "| Costs | 80 | 70 |",
    ]


def test_first_rows_without_labels_stay_data_when_no_labelled_row_follows() -> None:
    rows = render(
        "<td></td><td>Name</td><td>Role</td>",
        "<td></td><td>Ada</td><td>Owner</td>",
        "<td></td><td>Bo</td><td>Guest</td>",
    )
    assert rows == ["| Name | Role |", "| --- | --- |", "| Ada | Owner |", "| Bo | Guest |"]


def test_a_section_line_across_the_whole_table_carries_no_column_range() -> None:
    rows = render(
        "<th>Item</th><th>Now</th><th>Before</th>",
        '<td colspan="3">Assets:</td>',
        "<td>Cash</td><td>5</td><td>4</td>",
    )
    assert rows[2:] == ["| Assets: |  |  |", "| Cash | 5 | 4 |"]


def test_source_repeats_a_description_within_one_merged_label() -> None:
    advice = "Store the paper copy in a cool and dry place until the annual review is complete."
    instruction = f"<td><strong>Printed copies:</strong><br>{advice}</td>"
    rows = render(
        '<td rowspan="4">Storage</td><td>Keep electronic copies on the shared drive.</td>',
        instruction,
        instruction,
        f"<td><em>Originals:</em><br>{advice}</td>",
        f"<td>Storage</td>{instruction}",
    )
    assert len(rows) == 5
    assert rows[2] == f"| Storage | **Printed copies:**<br>{advice} (Repeated in 2 source rows.) |"
    assert rows[3].startswith("| Storage | *Originals:*") and "Repeated" not in rows[4]


def test_source_row_count_preserves_independent_records_and_link_destinations() -> None:
    note = "Store the printed copy in the location specified in the instructions for the file."
    rows = render(
        f'<td rowspan="6">Group</td><td><a href="/a">{note}</a></td>',
        f'<td><a href="/b">{note}</a></td>',
        f"<td><em>{note}</em></td>",
        f"<td>{note}</td>",
        "<td>23</td>",
        "<td>23</td>",
        f"<td>Separate observation</td><td>{note}</td>",
        f"<td>Separate observation</td><td>{note}</td>",
    )
    assert len(rows) == 9 and sum("23" in row for row in rows) == 2
    assert rows[-1] == rows[-2] and all("Repeated" not in row for row in rows)


def test_three_distinct_descriptions_under_a_single_label_keep_source_order() -> None:
    instructions = [
        f"Store the {copy} copy in the designated cabinet until the archive is open."
        for copy in ("signed", "original", "stamped")
    ]
    first, second, third = instructions
    rows = render(
        f'<td rowspan="3">Instructions</td><td>{first}</td>',
        f"<td>{second}</td>",
        f"<td>{third}</td>",
    )
    assert [rows[0], *rows[2:]] == [f"| Instructions | {entry} |" for entry in instructions]


def test_repeated_descriptions_ignore_layout_but_keep_the_authored_row_attributes() -> None:
    advice = "Store the printed copy in the designated cabinet until the archive is open."

    def row(height: int, **attrs: str) -> Node:
        box = replace(BOX, height=height)
        bold = replace(el("strong", advice), rect=box)
        cell = replace(el("td", bold), rect=box)
        return replace(el("tr", cell, **attrs), rect=box)

    first = el("tr", el("td", "Storage", rowspan="4"), el("td", "Keep electronic copies."))
    output = read(el("table", first, row(40), row(41), row(41, id="separate-record")))
    assert output.count(advice) == 2
    assert output.count("(Repeated in 2 source rows.)") == 1


def test_full_width_notes_preserve_the_columns_of_a_grouped_number_table() -> None:
    body = "<tr><th>Region</th><th>2031</th><th>2032</th></tr>"
    body += "<tr><td>West</td><td>1 234 567</td><td>89</td></tr>" * 4
    body += '<tr><td colspan="999">Provisional.</td></tr>'
    source = f"<table><caption>Annual totals at list prices.</caption>{body}</table>"

    output = html_markdown(source, "")

    assert "Annual totals at list prices." in output
    assert "| Region | 2031 | 2032 |\n| --- | --- | --- |" in output
    assert "| West | 1 234 567 | 89 |" in output
    assert output.count("Provisional.") == 1
