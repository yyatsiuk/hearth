"""A word that a narrow table cell wraps with no hyphen is one word again.

A word processor that wraps a cell between words leaves the space before the break in the
text ("Moderate " / "level"); a word too long for the cell is cut with nothing between its
halves ("Modera" / "te level"). A regulation's table printed its row label that way and read
as "Modera te level" (2026-12-19). The halves join only where the table's other wrapped
lines show that its producer keeps the space at a break: a PDF that drops every line-end
space wraps "station" / "between" the same way, and those stay two words.
"""

from hearth.engine.pdf.reader import read_pdf
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource
from tests.unit.engine.test_pdf_ruled_grid_pages import SIZE, _grid, _lines

COLUMNS = (72.0, 150.0, 395.0, 560.0)


def _levels(first_label: tuple[str, ...]) -> bytes:
    pdf = PdfBuilder().page()
    _grid(pdf, [100.0, 150.0, 235.0, 330.0], COLUMNS)
    for x, text in ((77, "Level"), (155, "Typical findings"), (400, "Review")):
        pdf.text(x, 130, text, size=SIZE)
    _lines(pdf, 77, 185, *first_label)
    _lines(pdf, 155, 185, "Stiffness after rest ", "and short walks ")
    _lines(pdf, 400, 185, "Every two ", "years ")
    _lines(pdf, 77, 270, "Severe ", "level ")
    _lines(pdf, 155, 270, "Pain at night and ", "limited reach ")
    _lines(pdf, 400, 270, "Every ", "year ")
    return pdf.build()


def test_a_word_cut_by_the_cell_edge_reads_as_one_word() -> None:
    md = read_pdf(resource(_levels(("Modera", "te level ")))).markdown
    assert "| Moderate level | Stiffness after rest and short walks | Every two years |" in md
    assert "| Severe level | Pain at night and limited reach | Every year |" in md


def test_a_break_between_words_keeps_its_space() -> None:
    md = read_pdf(resource(_levels(("Moderate ", "level ")))).markdown
    assert "| Moderate level | Stiffness after rest and short walks | Every two years |" in md
