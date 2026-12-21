"""A table that a page break cuts is joined across the break.

A public regulation printed 28 of its drawn tables as "Columns could not be aligned" on
2026-12-20, every one a single row drawn in its own box at a page edge:

- the rest of a row at the top of a page, where the table above had its header in the body
  font, so nothing told it apart from the start of another table;
- the same, where the page number above the table was grouped with the next paragraph on the
  previous page, so the two pages' margins did not match;
- a header row alone at the bottom of a page, whose rows are on the next page.
"""

from hearth.engine.pdf.reader import read_pdf
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource
from tests.unit.engine.test_pdf_ruled_grid_pages import NOTE, SIZE, _grid

HEADER = ((77, "Line"), (160, "Route"), (400, "Notes"))


def _table_ending_low(pdf: PdfBuilder, header_font: str) -> None:
    rows = [600.0, 650.0, 735.0, 800.0]
    _grid(pdf, rows)
    for x, text in HEADER:
        pdf.text(x, 630, text, font=header_font, size=SIZE)
    for x, text in ((77, "North"), (160, "Harbour"), (400, "Weekday")):
        pdf.text(x, 685, text, size=SIZE)
    for x, text in ((77, "South"), (160, "Market"), (400, "Evenings")):
        pdf.text(x, 770, text, size=SIZE)


def _rest_of_row_on_top(pdf: PdfBuilder) -> None:
    _grid(pdf, [72.0, 140.0])
    for x, text in ((77, "South"), (160, "Market, second part"), (400, "Late trains")):
        pdf.text(x, 100, text, size=SIZE)


JOINED = "| South | Market | Evenings |\n| South | Market, second part | Late trains |"


def test_the_rest_of_a_row_joins_a_table_whose_header_is_in_the_body_font() -> None:
    pdf = PdfBuilder().page()
    _table_ending_low(pdf, "helv")
    pdf.page()
    _rest_of_row_on_top(pdf)
    md = read_pdf(resource(pdf.build())).markdown
    assert JOINED in md and NOTE not in md, md


def test_a_page_number_grouped_with_the_next_paragraph_is_still_page_furniture() -> None:
    pdf = PdfBuilder().page()
    pdf.text(300, 40, "1", size=10)
    for step, line in enumerate(("Opening hours of the line, as agreed with", "the town.")):
        pdf.text(72, 52 + step * 15, line, size=SIZE)
    _table_ending_low(pdf, "hebo")
    pdf.page()
    pdf.text(300, 40, "2", size=10)
    _rest_of_row_on_top(pdf)
    md = read_pdf(resource(pdf.build())).markdown
    assert JOINED in md and NOTE not in md, md


def _header_alone_at_the_bottom(pdf: PdfBuilder, columns: tuple[float, ...] | None) -> None:
    pdf.page()
    pdf.text(72, 600, "Timetable of the line.", size=SIZE)
    _grid(pdf, [730.0, 790.0], *(() if columns is None else (columns,)))
    for x, text in HEADER:
        pdf.text(x, 765, text, font="hebo", size=SIZE)


def _rows_on_top(pdf: PdfBuilder, columns: tuple[float, ...] | None) -> None:
    pdf.page()
    _grid(pdf, [72.0, 130.0, 190.0], *(() if columns is None else (columns,)))
    for x, text in ((77, "North"), (160, "Harbour"), (400, "Weekday")):
        pdf.text(x, 105, text, size=SIZE)
    for x, text in ((77, "South"), (160, "Market"), (400, "Evenings")):
        pdf.text(x, 165, text, size=SIZE)


def test_a_header_row_alone_at_the_bottom_heads_the_rows_on_the_next_page() -> None:
    pdf = PdfBuilder()
    _header_alone_at_the_bottom(pdf, None)
    _rows_on_top(pdf, None)
    md = read_pdf(resource(pdf.build())).markdown
    expected = (
        "| Line | Route | Notes |\n| --- | --- | --- |\n"
        "| North | Harbour | Weekday |\n| South | Market | Evenings |"
    )
    assert expected in md and NOTE not in md, md


def test_a_header_row_does_not_head_a_table_with_other_columns() -> None:
    pdf = PdfBuilder()
    _header_alone_at_the_bottom(pdf, None)
    _rows_on_top(pdf, (72.0, 250.0, 330.0, 560.0))
    md = read_pdf(resource(pdf.build())).markdown
    assert NOTE in md and "Line Route Notes" in md, md


def test_a_page_number_block_with_an_empty_line_is_still_page_furniture() -> None:
    pdf = PdfBuilder().page()
    pdf.text(300, 40, "1", size=10)
    _table_ending_low(pdf, "hebo")
    pdf.page()
    pdf.text(300, 40, "2", size=10)
    pdf.text(300, 55, " ", size=10)
    _rest_of_row_on_top(pdf)
    md = read_pdf(resource(pdf.build())).markdown
    assert JOINED in md and NOTE not in md, md


def test_the_rest_of_a_row_set_in_another_face_still_joins() -> None:
    pdf = PdfBuilder().page()
    _table_ending_low(pdf, "hebo")
    pdf.page()
    _grid(pdf, [72.0, 140.0])
    for x, text in ((77, "South"), (160, "Market, second part"), (400, "Late trains")):
        pdf.text(x, 100, text, font="cour", size=SIZE)
    md = read_pdf(resource(pdf.build())).markdown
    assert JOINED in md and NOTE not in md, md
