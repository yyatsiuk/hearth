"""Printed headings can correct an incomplete or misnested PDF bookmark tree."""

import pytest

from hearth.engine.pdf.reader import read_pdf
from hearth.output.sections import sections
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource


def _body(pdf: PdfBuilder, y: int) -> None:
    pdf.text(
        72,
        y,
        "This longer ordinary paragraph establishes the body font and gives context.",
        size=10,
    )


@pytest.mark.parametrize(
    ("label", "y", "bookmarked", "on_outline"),
    [
        ("2028", 90, False, False),
        ("2028", 180, False, True),
        ("2028", 90, True, True),
        ("Winter", 90, False, True),
    ],
)
def test_only_an_unbookmarked_year_line_attached_to_the_cover_title_is_plain_text(
    label: str, y: int, bookmarked: bool, on_outline: bool
) -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 60, "Annual field handbook", size=28, font="hebo")
    pdf.text(72, y, "Edition for ", size=14)
    pdf.text(136, y, label, size=22, font="hebo")
    _body(pdf, 240)
    if bookmarked:
        pdf.bookmark(1, f"Edition for {label}", 1, y - 14)
    doc = read_pdf(resource(pdf.build()))
    title = f"Edition for {label}"
    assert title in doc.markdown
    expected = ["Annual field handbook", title] if on_outline else ["Annual field handbook"]
    assert [s.title for s in sections(doc.markdown)] == expected


def test_opening_sections_with_emphasized_years_keep_their_headings() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 60, "Operating results", size=28, font="hebo")
    for y, year in ((90, "2025"), (240, "2024")):
        pdf.text(72, y, "Revenue in ", size=14)
        pdf.text(145, y, year, size=22, font="hebo")
        _body(pdf, y + 40)
    doc = read_pdf(resource(pdf.build()))
    assert [s.title for s in sections(doc.markdown)] == [
        "Operating results",
        "Revenue in 2025",
        "Revenue in 2024",
    ]


def test_peers_with_matching_numbering_and_face_take_the_same_bookmark_level() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 70, "Procedures", size=18)
    for n, level in ((1, 2), (2, 3), (3, 2)):
        y = 90 + n * 60
        pdf.text(72, y, f"Trial {n}", size=12, font="hebo")
        _body(pdf, y + 20)
        if n == 1:
            pdf.bookmark(1, "Procedures", 1, 64)
        pdf.bookmark(level, f"Trial {n}", 1, y - 7)
    outline = sections(read_pdf(resource(pdf.build())).markdown)
    assert [(s.title, s.level) for s in outline] == [
        ("Procedures", 1),
        ("Trial 1", 2),
        ("Trial 2", 2),
        ("Trial 3", 2),
    ]


def test_missing_numbered_siblings_use_bookmarked_style_even_before_the_first_bookmark() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 70, "Document", size=20)
    pdf.bookmark(1, "Document", 1, 64)
    for n in range(1, 4):
        pdf.page()
        pdf.text(72, 80, f"{n}. Survey region", size=16, font="hebo")
        _body(pdf, 104)
        if n == 2:
            pdf.bookmark(2, "2. Survey region", n + 1, 65)
        pdf.text(72, 180, "8. Complete the checklist", size=10)
    outline = sections(read_pdf(resource(pdf.build())).markdown)
    assert [(s.title, s.level) for s in outline] == [
        ("Document", 1),
        *((f"{n}. Survey region", 2) for n in range(1, 4)),
    ]


def test_missing_lettered_series_separates_headings_from_following_body() -> None:
    pdf = PdfBuilder().page()
    for i, label in enumerate("ABC"):
        y = 100 + i * 100
        pdf.text(72, y, f"{label}. Results for the", size=14, font="hebo")
        pdf.text(72, y + 16, "next batch", size=14, font="hebo")
        _body(pdf, y + 30)
    pdf.text(72, 560, "D. Complete these items", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert [(s.title, s.level) for s in sections(doc.markdown)] == [
        (f"{label}. Results for the next batch", 2) for label in "ABC"
    ]
    assert doc.markdown.count("This longer ordinary paragraph") == 3


def test_display_lines_join_only_when_they_continue_the_title() -> None:
    pdf = PdfBuilder().page()
    pdf.text(100, 72, "Measurements in coastal habitats", size=20, font="hebo")
    pdf.text(145, 96, "during the winter", size=20, font="hebo")
    _body(pdf, 170)
    pdf.text(72, 250, "1. Sites", size=14, font="hebo")
    # The PDF stores the nearby labels as separate text blocks.
    _body(pdf, 310)
    pdf.text(105, 268, "2. Results", size=14, font="hebo")
    doc = read_pdf(resource(pdf.build()))
    assert [s.title for s in sections(doc.markdown)] == [
        "Measurements in coastal habitats during the winter",
        "1. Sites",
        "2. Results",
    ]


def test_number_and_title_printed_at_separate_positions_stay_together() -> None:
    pdf = PdfBuilder().page()
    for n, title in enumerate(("Background", "New results", "Limitations"), 1):
        y = n * 90
        pdf.text(70, y, f"2.{n}", font="hebo", size=14)
        pdf.text(115, y, title, font="hebo", size=14)
        _body(pdf, y + 24)
    doc = read_pdf(resource(pdf.build()))
    assert [s.title for s in sections(doc.markdown)] == [
        "2.1 Background",
        "2.2 New results",
        "2.3 Limitations",
    ]


def test_numbering_that_restarts_under_an_appendix_keeps_its_own_level() -> None:
    pdf = PdfBuilder().page()
    headings = [
        ("Handbook", 1),
        ("1. Introduction", 2),
        ("2. Operation", 2),
        ("Appendix", 2),
        ("1. Cleaning", 3),
        ("2. Disposal", 3),
    ]
    for index, (title, level) in enumerate(headings):
        y = 80 + index * 65
        pdf.text(72, y, title, font="hebo", size=14)
        _body(pdf, y + 30)
        pdf.bookmark(level, title, 1, y - 8)
    outline = sections(read_pdf(resource(pdf.build())).markdown)
    assert [(s.title, s.level) for s in outline] == headings
    assert outline[-1].path == ("Handbook", "Appendix", "2. Disposal")


def test_named_series_can_follow_a_display_heading_when_the_body_size_changes() -> None:
    pdf = PdfBuilder()
    for n, body in ((1, 10), (2, 16)):
        pdf.page()
        pdf.text(72, 70, f"Station {n}", size=16)
        pdf.text(
            72, 130, "Ordinary explanatory text determines the body size on this page.", size=body
        )
        pdf.text(72, 250, f"Plate {n}: local observations", size=11, font="hebo")
    # The next label sits inside prose in the same face, unlike the free-standing headings.
    pdf.text(72, 350, "Station 3: quoted in the paragraph", size=16)
    pdf.text(72, 364, "The small type belongs to the surrounding paragraph.", size=12)
    outline = sections(read_pdf(resource(pdf.build())).markdown)
    assert [(s.title, s.level) for s in outline] == [("Station 1", 2), ("Station 2", 2)]


def test_chapter_label_above_a_bookmarked_title_does_not_open_an_extra_section() -> None:
    pdf = PdfBuilder()
    for n, title in enumerate(("Initial conditions", "Analysis", "Conclusions"), 1):
        pdf.page()
        pdf.text(72, 80, f"Chapter {n}", font="hebo", size=18)
        pdf.text(72, 116, title, font="hebo", size=18)
        _body(pdf, 180)
        pdf.bookmark(1, title, n, 100)
    titles = [s.title for s in sections(read_pdf(resource(pdf.build())).markdown)]
    assert "Analysis" in titles and "Conclusions" in titles
    assert "Chapter 2" not in titles and "Chapter 3" not in titles
