"""Ruled grids whose cells hold justified text, tall rows or rows that continue on a page.

Every cell paints its own borders, as word processors do: each row's vertical pieces stop a
few points short of the rules around it. Text inside a cell can be spread to both margins, so
one printed line is several pieces with wide gaps between them.
"""

from itertools import pairwise

from reportlab.pdfbase import pdfmetrics

from hearth.engine.pdf.reader import read_pdf
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource

SIZE = 14
COLUMNS = (72.0, 155.0, 395.0, 560.0)
NOTE = "Columns could not be aligned."


def _grid(pdf: PdfBuilder, rows: list[float], columns: tuple[float, ...] = COLUMNS) -> None:
    for y in rows:
        pdf.line(columns[0], y, columns[-1], y)
    for top, bottom in pairwise(rows):
        for x in columns:
            pdf.line(x, top + 5.3, x, bottom - 0.3)


def _justified(pdf: PdfBuilder, x0: float, x1: float, baseline: float, text: str) -> None:
    """Spread the words of one line to both margins, as justified text is printed."""
    words = text.split()
    widths = [pdfmetrics.stringWidth(word, "Helvetica", SIZE) for word in words]
    gap = (x1 - x0 - sum(widths)) / (len(words) - 1)
    x = x0
    for word, width in zip(words, widths, strict=True):
        pdf.text(x, baseline, word, size=SIZE)
        x += width + gap


def _lines(pdf: PdfBuilder, x: float, baseline: float, *lines: str) -> None:
    for step, line in enumerate(lines):
        pdf.text(x, baseline + step * 17, line, size=SIZE)


def _timetable_with_justified_cells() -> bytes:
    pdf = PdfBuilder().page()
    rows = [100.0, 150.0, 235.0, 330.0]
    _grid(pdf, rows)
    pdf.text(77, 130, "Line", size=SIZE)
    pdf.text(160, 130, "Route description", size=SIZE)
    _justified(pdf, 400, 555, 130, "Service notes")
    pdf.text(77, 185, "North", size=SIZE)
    _lines(pdf, 160, 185, "Runs hourly from the harbour")
    _justified(pdf, 400, 555, 185, "Weekday service")
    _lines(pdf, 400, 202, "and market days")
    pdf.text(77, 270, "South", size=SIZE)
    _lines(pdf, 160, 270, "Stops at every station", "between the two terminals")
    _justified(pdf, 400, 555, 270, "Evening trains run")
    _justified(pdf, 400, 555, 287, "only when late")
    _lines(pdf, 400, 304, "Bring a ticket.")
    return pdf.build()


def test_justified_text_in_a_fully_ruled_grid_does_not_make_the_table_ambiguous() -> None:
    md = read_pdf(resource(_timetable_with_justified_cells())).markdown
    assert NOTE not in md
    assert "| Line | Route description | Service notes |\n| --- | --- | --- |" in md
    assert "| North | Runs hourly from the harbour | Weekday service and market days |" in md
    assert (
        "| South | Stops at every station between the two terminals | "
        "Evening trains run only when late Bring a ticket. |"
    ) in md


def test_pieces_of_one_printed_line_stay_in_reading_order_inside_a_cell() -> None:
    # The pieces of one line have slightly different tops (a taller letter or another face);
    # sorting by the top first read "or" and "ends" ahead of "Weekday".
    pdf = PdfBuilder().page()
    _grid(pdf, [100.0, 150.0, 235.0])
    for x, text in ((77, "Line"), (160, "Route"), (400, "Notes")):
        pdf.text(x, 130, text, size=SIZE)
    pdf.text(77, 185, "North", size=SIZE)
    pdf.text(160, 185, "Harbour", size=SIZE)
    for x, word, size in ((400, "Weekday", 14), (480, "or", 12.6), (520, "ends", 14)):
        pdf.text(x, 185, word, size=size)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| North | Harbour | Weekday or ends |" in md


def test_a_row_taller_than_its_neighbours_stays_in_the_table() -> None:
    # A narrow column wraps into many lines, so one row is taller than twelve body sizes.
    pdf = PdfBuilder().page()
    rows = [100.0, 150.0, 235.0, 500.0]
    _grid(pdf, rows)
    for x, text in ((77, "Line"), (160, "Route"), (400, "Notes")):
        pdf.text(x, 130, text, size=SIZE)
    for x, text in ((77, "North"), (160, "Harbour"), (400, "Weekday")):
        pdf.text(x, 185, text, size=SIZE)
    pdf.text(77, 270, "South", size=SIZE)
    pdf.text(160, 270, "Market", size=SIZE)
    _lines(pdf, 400, 270, *(f"Stop {n}" for n in range(1, 15)))
    md = read_pdf(resource(pdf.build())).markdown
    assert "| North | Harbour | Weekday |" in md
    assert "| South | Market | Stop 1 Stop 2" in md
    assert "Stop 14 |" in md


def _first_page_of_a_long_table(pdf: PdfBuilder) -> None:
    pdf.page()
    rows = [600.0, 650.0, 735.0, 800.0]
    _grid(pdf, rows)
    for x, text in ((77, "Line"), (160, "Route"), (400, "Notes")):
        pdf.text(x, 630, text, font="hebo", size=SIZE)
    for x, text in ((77, "North"), (160, "Harbour"), (400, "Weekday")):
        pdf.text(x, 685, text, size=SIZE)
    for x, text in ((77, "South"), (160, "Market"), (400, "Evenings")):
        pdf.text(x, 770, text, size=SIZE)


def test_a_boxed_row_at_the_top_of_the_next_page_continues_the_table() -> None:
    pdf = PdfBuilder()
    _first_page_of_a_long_table(pdf)
    pdf.page()
    _grid(pdf, [72.0, 140.0])
    for x, text in ((77, "South"), (160, "Market, second part"), (400, "Late trains")):
        pdf.text(x, 100, text, size=SIZE)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| South | Market | Evenings |\n| South | Market, second part | Late trains |" in md
    assert NOTE not in md


def test_a_boxed_row_that_cannot_join_a_table_says_its_columns_are_not_aligned() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 60, "Opening hours", size=SIZE)
    _grid(pdf, [100.0, 170.0])
    for x, text in ((77, "Reading hall"), (160, "Open daily"), (400, "Closed on holidays")):
        pdf.text(x, 130, text, size=SIZE)
    md = read_pdf(resource(pdf.build())).markdown
    assert NOTE in md
    assert "Reading hall Open daily Closed on holidays" in md


def test_the_rest_of_a_row_with_text_in_one_cell_continues_the_table() -> None:
    pdf = PdfBuilder()
    _first_page_of_a_long_table(pdf)
    pdf.page()
    _grid(pdf, [72.0, 140.0])
    pdf.text(400, 100, "Late trains", size=SIZE)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| South | Market | Evenings |\n|  |  | Late trains |" in md
    assert NOTE not in md


def test_a_row_with_text_in_one_cell_in_the_middle_of_a_page_stays_text() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 60, "Opening hours", size=SIZE)
    pdf.text(72, 85, "Visitors may ask at the desk.", size=SIZE)
    _grid(pdf, [100.0, 170.0])
    pdf.text(400, 130, "Closed on holidays", size=SIZE)
    md = read_pdf(resource(pdf.build())).markdown
    assert NOTE not in md and "Closed on holidays" in md
