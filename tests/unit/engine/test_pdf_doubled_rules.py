"""A border drawn as two close lines is one column edge, not an empty column between them.

Word processors can draw a cell border as a double line a few points apart. Each line was a
column edge, so a column too narrow to hold a letter sat between them, empty in every row,
and the table failed as implausible: three pages of a public regulation printed their
tables as loose lines of prose (2026-12-20).
"""

from itertools import pairwise

from hearth.engine.pdf.reader import read_pdf
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource
from tests.unit.engine.test_pdf_ruled_grid_pages import SIZE, _lines

ROWS = (100.0, 150.0, 235.0, 330.0)
EDGES = (72.0, 150.0, 395.0, 560.0)


def _table(doubled: tuple[float, ...]) -> bytes:
    pdf = PdfBuilder().page()
    for y in ROWS:
        pdf.line(EDGES[0], y, EDGES[-1], y)
    for x in (*EDGES, *doubled):
        pdf.line(x, ROWS[0], x, ROWS[-1])
    for x, text in ((77, "Level"), (160, "Typical findings"), (400, "Review")):
        pdf.text(x, 130, text, size=SIZE)
    _lines(pdf, 77, 185, "Moderate")
    _lines(pdf, 160, 185, "Stiffness after rest")
    _lines(pdf, 400, 185, "Every two years")
    _lines(pdf, 77, 270, "Severe")
    _lines(pdf, 160, 270, "Pain at night")
    _lines(pdf, 400, 270, "Every year")
    return pdf.build()


EXPECTED = (
    "| Level | Typical findings | Review |\n| --- | --- | --- |\n"
    "| Moderate | Stiffness after rest | Every two years |\n"
    "| Severe | Pain at night | Every year |"
)


def test_a_doubled_inner_border_is_one_column_edge() -> None:
    assert EXPECTED in read_pdf(resource(_table((EDGES[1] + 3,)))).markdown


def test_a_doubled_outer_border_adds_no_column() -> None:
    assert EXPECTED in read_pdf(resource(_table((EDGES[0] + 3, EDGES[-1] - 3)))).markdown


def test_a_single_border_reads_the_same() -> None:
    assert EXPECTED in read_pdf(resource(_table(()))).markdown


# A full-width section row splits one drawn frame into two tables: no vertical line is drawn
# through it and its title runs across the column edges. The same regulation used one
# between a first assessment and the criteria for a second review.
SECTIONED = (100.0, 150.0, 210.0, 240.0, 290.0, 350.0)


def _sectioned(doubled: tuple[float, ...]) -> bytes:
    pdf = PdfBuilder().page()
    for y in SECTIONED:
        pdf.line(EDGES[0], y, EDGES[-1], y)
    section = (SECTIONED[2], SECTIONED[3])
    for x in (*EDGES, *doubled):
        inner = EDGES[0] + _SIDE < x < EDGES[-1] - _SIDE
        for top, bottom in pairwise(SECTIONED):
            if not (inner and (top, bottom) == section):
                pdf.line(x, top, x, bottom)
    for base in (130, 270):
        for x, text in ((77, "Level"), (160, "Typical findings"), (400, "Review")):
            pdf.text(x, base, text, size=SIZE)
    for x, text in ((77, "Moderate"), (160, "Stiffness after rest"), (400, "Every two years")):
        pdf.text(x, 185, text, size=SIZE)
    pdf.text(100, 230, "Criteria at the second review:", size=SIZE)
    for x, text in ((77, "Severe"), (160, "Pain at night"), (400, "Every year")):
        pdf.text(x, 325, text, size=SIZE)
    return pdf.build()


_SIDE = 6.0
FIRST = (
    "| Level | Typical findings | Review |\n| --- | --- | --- |\n"
    "| Moderate | Stiffness after rest | Every two years |"
)
SECOND = (
    "| Level | Typical findings | Review |\n| --- | --- | --- |\n"
    "| Severe | Pain at night | Every year |"
)


def _assert_two_tables(md: str) -> None:
    assert FIRST in md and SECOND in md, md
    assert md.index(FIRST) < md.index("Criteria at the second review:") < md.index(SECOND)
    assert "Columns could not be aligned." not in md


def test_a_section_row_splits_the_frame_into_two_tables() -> None:
    _assert_two_tables(read_pdf(resource(_sectioned(()))).markdown)


def test_a_section_row_in_a_doubled_border_frame_splits_it_too() -> None:
    _assert_two_tables(read_pdf(resource(_sectioned((EDGES[1] + 3,)))).markdown)
