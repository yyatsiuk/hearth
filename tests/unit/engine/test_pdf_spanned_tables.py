"""Ruled records, including shared cells and tables crossing a page break."""

import pytest

from hearth.engine.pdf.reader import _parse_pdf
from hearth.engine.pdf.spanned_tables import spanned_table
from hearth.engine.pdf.tables import _Rule
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource


def test_multiple_measured_records_inside_one_pair_of_rules() -> None:
    pdf = PdfBuilder().page()
    for y in (50, 75, 140):
        pdf.line(40, y, 170, y).line(170, y, 300, y)
    for y, label, value in [(68, "Variety", "Factor"), (92, "Amber", "0.25"), (110, "Blue", "1.5")]:
        pdf.text(45, y, label, size=10).text(185, y, value, size=10)
    md = _parse_pdf(resource(pdf.build())).markdown
    assert "| Amber | 0.25 |\n| Blue | 1.5 |" in md


@pytest.mark.parametrize("new_caption", [False, True])
def test_tall_bounded_row_and_headerless_continuation(new_caption: bool) -> None:
    pdf = PdfBuilder().page()
    pdf.text(40, 32, "Packing guide")
    for y in (100, 130, 420, 710):
        pdf.line(40, y, 380, y)
    for x in (40, 220, 380):
        pdf.line(x, 100, x, 710)
    pdf.text(44, 120, "Container", font="hebo").text(226, 120, "Limit", font="hebo")
    pdf.text(44, 146, "Short and wide").text(44, 396, "reinforced crates")
    pdf.text(226, 276, "32 units").text(44, 685, "Narrow crates").text(226, 685, "18 units")
    pdf.text(40, 809, "Page 1")
    for number, first, second in [(2, "Insulated", "Lined"), (3, "Stackable", "Folding")]:
        pdf.page().text(40, 32, "Packing guide")
        if number == 3 and new_caption:
            pdf.text(40, 53, "Table 2. Weather limits")
        end = 710 if number == 2 else 119
        for y in (65, 92, end):
            pdf.line(40, y, 380, y)
        for x in (40, 220, 380):
            pdf.line(x, 65, x, end)
        pdf.text(44, 84, first + " crates").text(226, 84, "12 units")
        pdf.text(44, end - 8, second + " crates").text(226, end - 8, "8 units")
        pdf.text(40, 809, f"Page {number}")
    md = _parse_pdf(resource(pdf.build())).markdown
    assert "| Short and wide reinforced crates | 32 units |" in md
    assert (
        "| Narrow crates | 18 units |\n| Insulated crates | 12 units |\n| Lined crates | 8 units |"
    ) in md
    assert "<!-- table data rows 3-4 on page 2 -->" in md
    assert "<!-- page 2 -->" in md and "<!-- page 3 -->" in md
    if new_caption:
        assert md.count("| --- | --- |") == 2
        assert md.index("Table 2. Weather limits") < md.index("| Stackable crates")
        return
    assert md.count("| --- | --- |") == 1
    assert (
        "| Lined crates | 8 units |\n| Stackable crates | 12 units |\n| Folding crates | 8 units |"
        in md
    )
    assert "<!-- table data rows 5-6 on page 3 -->" in md


def test_divider_with_unmatched_ends_leaves_table_for_other_readers() -> None:
    full = [_Rule(10, 200, 20), _Rule(13, 203, 50), _Rule(10, 200, 110)]
    assert spanned_table((10, 20, 200, 110), full, (60, 130), full, [], [], 10) is None


@pytest.mark.parametrize("ambiguous", [False, True])
def test_shared_fee_applies_to_every_row_and_shifted_figures_stay_in_cells(ambiguous: bool) -> None:
    pdf = PdfBuilder().page()
    for y in (50, 95, 155):
        pdf.line(40, y, 370, y)
    pdf.line(130, 72, 370, 72)
    for x in (40, 130, 290, 370):
        pdf.line(x, 50, x, 155)
    pdf.line(210, 72, 210, 155)
    for y in (115, 135):
        pdf.line(40, y, 130, y).line(210, y, 370, y)
    pdf.text(44, 80, "Zone").text(180, 65, "Local").text(300, 65, "Total")
    pdf.text(140, 89, "Basic").text(226, 89, "Extra").text(300, 89, "All")
    if ambiguous:
        pdf.text(192, 89, "unclear heading")
    pdf.text(148, 129, "22")
    for i, label in enumerate(("Amber", "Blue", "Green")):
        y = 108 + 20 * i
        pdf.text(46, y, label).text(303, y, str(50 + i))
        if i != 1:
            pdf.text(221, y + 4, str(28 + i))
    md = _parse_pdf(resource(pdf.build())).markdown
    if ambiguous:
        assert "Columns could not be aligned." in md
        assert "Amber 28 50" in md and "Green 30 52" in md
        return
    assert "| Zone | Local / Basic | Local / Extra | Total / All |" in md
    assert "| Amber | 22 | 28 | 50 |\n| Blue | 22 |  | 51 |\n| Green | 22 | 30 | 52 |" in md


def test_shaded_category_preserves_text_and_numeric_cells_in_their_printed_rows() -> None:
    pdf = PdfBuilder().page()
    y = 60
    for title, records in [
        ("Coastal", [("Cliffs", "Bays"), ("Shoals", "Dunes")]),
        ("Materials", [("Oak", "12"), ("Steel", "34")]),
    ]:
        for x in (40, 190):
            pdf.fill(x, y, x + 150, y + 20)
        pdf.text(45, y + 14, title, font="hebo")
        y += 20
        for a, b in records:
            for x in (40, 190):
                pdf.fill(x, y, x + 150, y + 20)
            pdf.text(45, y + 14, a).text(195, y + 14, b)
            y += 20
    md = _parse_pdf(resource(pdf.build())).markdown
    assert "Coastal\n\n|  |  |\n| --- | --- |\n| Cliffs | Bays |\n| Shoals | Dunes |" in md
    assert "Materials\n\n|  |  |\n| --- | --- |\n| Oak | 12 |\n| Steel | 34 |" in md


def test_same_ruled_grid_in_the_middle_of_each_page_stays_separate() -> None:
    pdf = PdfBuilder()
    for label in ("Blue", "Yellow"):
        pdf.page()
        for y in (300, 325, 350, 375):
            pdf.line(40, y, 380, y)
        for x in (40, 220, 380):
            pdf.line(x, 300, x, 375)
        pdf.text(46, 321, "Shade", font="hebo").text(227, 321, "Amount", font="hebo")
        pdf.text(46, 346, label).text(227, 346, "11")
        pdf.text(46, 371, "Green").text(227, 371, "12")
    md = _parse_pdf(resource(pdf.build())).markdown
    assert md.count("| Shade | Amount |") == 2
    assert "<!-- page 2 -->\n\n| Shade | Amount |" in md


def test_value_spanning_named_columns_keeps_row_without_assigning_it_to_a_leaf() -> None:
    pdf = PdfBuilder().page()
    for y in (50, 95, 115, 155):
        pdf.line(40, y, 370, y)
    pdf.line(130, 72, 370, 72)
    pdf.line(40, 135, 130, 135).line(210, 135, 370, 135)
    for x in (40, 130, 290, 370):
        pdf.line(x, 50, x, 155)
    pdf.line(210, 72, 210, 95).line(210, 115, 210, 155)
    pdf.text(44, 80, "Zone").text(180, 65, "Local").text(300, 65, "Total")
    pdf.text(140, 89, "Basic").text(226, 89, "Extra").text(300, 89, "All")
    pdf.text(46, 110, "Yellow").text(196, 110, "N/A").text(305, 110, "50")
    pdf.text(46, 129, "Green").text(148, 134, "22").text(220, 129, "28").text(305, 129, "51")
    pdf.text(46, 148, "Blue").text(220, 148, "29").text(305, 148, "52")
    md = _parse_pdf(resource(pdf.build())).markdown
    assert "Columns could not be aligned." in md and "Yellow N/A 50" in md
    assert "| Yellow | N/A |" not in md


def test_numeric_continuation_can_use_a_header_from_the_previous_page() -> None:
    pdf = PdfBuilder()
    for top, records in [
        (640, [("Material", "Rate", "Total"), ("Oak", "12", "34"), ("Steel", "56", "78")]),
        (40, [("Glass", "90", "101"), ("Stone", "110", "120")]),
    ]:
        pdf.page()
        bottom = top + 40 * len(records)
        for y in range(top, bottom + 1, 40):
            pdf.line(40, y, 410, y)
        for x in (40, 190, 300, 410):
            pdf.line(x, top, x, bottom)
        for i, row in enumerate(records):
            for x, value in zip((46, 200, 310), row, strict=True):
                pdf.text(
                    x, top + 40 * i + 25, value, font="hebo" if top == 640 and i == 0 else "helv"
                )
    raw = resource(pdf.build())
    md = _parse_pdf(raw).markdown
    assert "| Steel | 56 | 78 |\n| Glass | 90 | 101 |\n| Stone | 110 | 120 |" in md
    assert md.count("| --- | --- | --- |") == 1
    assert "Columns could not be aligned." in _parse_pdf(raw, first_page=2).markdown
