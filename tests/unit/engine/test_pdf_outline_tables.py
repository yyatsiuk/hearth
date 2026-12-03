"""PDF bookmarks become nested headings; ruled tables become Markdown tables."""

from datetime import UTC, datetime
from itertools import pairwise

from hearth.engine.direct.client import RawResource
from hearth.engine.pdf.reader import read_pdf
from hearth.engine.pdf.source import Rejected, opened
from hearth.output.sections import section_document, sections
from tests.support.pdf_builder import PdfBuilder


def resource(body: bytes) -> RawResource:
    return RawResource(
        url="https://example.com/spec.pdf",
        final_url="https://example.com/spec.pdf",
        status=200,
        headers={"content-type": "application/pdf"},
        body=body,
        fetched_at=datetime.now(UTC),
    )


def _spec_with_bookmarks() -> bytes:
    # Sub-section headings are bold at body size, as in RFC PDFs, so font size alone misses them.
    pdf = PdfBuilder().page()
    pdf.text(72, 72, "15. Status Codes", font="hebo", size=12)
    pdf.text(72, 100, "Status codes describe the result.", size=10)
    pdf.text(72, 140, "15.1. Overview of Status Codes", font="hebo", size=10)
    pdf.text(72, 160, "The overview paragraph.", size=10)
    pdf.text(72, 200, "15.3.1. 200 OK", font="hebo", size=10)
    pdf.text(72, 220, "The request has succeeded.", size=10)
    pdf.page()
    pdf.text(72, 72, "Text that continues the 200 section.", size=10)
    pdf.text(72, 120, "The not-found paragraph.", size=10)
    pdf.bookmark(1, "15. Status Codes", 1, 60)
    pdf.bookmark(2, "15.1. Overview of Status Codes", 1, 128)
    pdf.bookmark(2, "15.3. Successful 2xx", 1, 188)
    pdf.bookmark(3, "15.3.1. 200 OK", 1, 188)
    pdf.bookmark(3, "15.5.5. 404 Not Found", 2, 108)
    return pdf.build()


def test_bookmark_tree_becomes_nested_headings() -> None:
    doc = read_pdf(resource(_spec_with_bookmarks()))
    assert doc.status == "ok", doc.error
    assert "# 15. Status Codes" in doc.markdown
    assert "## 15.1. Overview of Status Codes" in doc.markdown
    assert "### 15.3.1. 200 OK" in doc.markdown
    # A bookmark with no matching text still opens a section where its destination points.
    assert "### 15.5.5. 404 Not Found" in doc.markdown
    found = {section.title: section for section in sections(doc.markdown)}
    assert found["15.3.1. 200 OK"].path == (
        "15. Status Codes",
        "15.3. Successful 2xx",
        "15.3.1. 200 OK",
    )


def test_bookmark_section_reads_only_its_own_text() -> None:
    doc = read_pdf(resource(_spec_with_bookmarks()))
    narrowed, where = section_document(doc, "15.3.1. 200 OK")
    assert "The request has succeeded." in narrowed.markdown
    assert "Text that continues the 200 section." in narrowed.markdown
    assert "The overview paragraph." not in narrowed.markdown
    assert "The not-found paragraph." not in narrowed.markdown
    assert "15. Status Codes > 15.3. Successful 2xx > 15.3.1. 200 OK" in where


def test_bookmark_matches_a_long_wrapped_heading_without_repeating_it() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 72, "1. Sites", font="hebo", size=15)
    pdf.text(72, 100, "The first section describes the stations under study.", size=10)
    pdf.bookmark(1, "1. Sites", 1, 65)
    lines = ["2. Changes in", "river flow", "during the", "winter and", "spring seasons"]
    title = " ".join(lines)
    pdf.text(72, 160, "\n".join(lines), font="hebo", size=15)
    pdf.text(72, 270, "Measurements were taken monthly.", size=10)
    pdf.bookmark(1, title, 1, 149)
    doc = read_pdf(resource(pdf.build()))
    assert [s.title for s in sections(doc.markdown)] == ["1. Sites", title]
    assert doc.markdown.count("2. Changes in") == 1
    assert f"# {title}\n\nMeasurements were taken monthly." in doc.markdown


def test_similar_multiline_paragraph_remains_text_at_an_unmatched_bookmark() -> None:
    pdf = PdfBuilder().page()
    title = "Measurements of winter flow in the upper catchment"
    pdf.bookmark(1, title, 1, 55)
    pdf.text(72, 80, "Measurements of\nwinter flow in\nthe upper\ncatchment vary.", size=11)
    doc = read_pdf(resource(pdf.build()))
    assert [s.title for s in sections(doc.markdown)] == [title]
    assert "Measurements of winter flow in the upper catchment vary." in doc.markdown


def test_number_in_prose_does_not_attach_a_distant_bookmark_to_four_lines() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 90, "See 2024\noperating\nincome\nfigures.", size=11)
    pdf.text(72, 230, "These are the figures for the current reporting period.", size=11)
    pdf.bookmark(1, "Operating income figures", 1, 218)
    doc = read_pdf(resource(pdf.build()))
    assert "See 2024 operating income figures.\n\n# Operating income figures" in doc.markdown
    assert "# Operating income figures\n\nThese are the figures" in doc.markdown


def test_pdf_without_bookmarks_keeps_heading_heuristics() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 72, "A Large Title", size=24)
    pdf.text(72, 110, "15.1. Overview of Status Codes", font="hebo", size=10)
    pdf.text(72, 130, "Body text of the overview.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "# A Large Title" in doc.markdown
    assert "#  15.1" not in doc.markdown and "# 15.1" not in doc.markdown


def _cell_borders(pdf: PdfBuilder, rows: list[float], columns: list[float]) -> None:
    # Each cell paints its own thin borders, so rules break at column edges (RFC 9110 Table 1).
    for y in rows:
        for left, right in pairwise(columns):
            pdf.fill(left, y, right, y + 0.75)
    for top, bottom in pairwise(rows):
        for x in (columns[0], columns[-1]):
            pdf.fill(x, top, x + 0.75, bottom)


def test_ruled_table_becomes_markdown_table() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 60, "Obsoleted documents are listed below.", size=10)
    rows = [80.0, 100.0, 120.0, 152.0]
    columns = [70.0, 330.0, 420.0, 480.0]
    _cell_borders(pdf, rows, columns)
    for x, text in ((74, "Title"), (334, "Reference"), (424, "See")):
        pdf.text(x, 94, text, font="hebo", size=10)
    for x, text in ((74, "HTTP Over TLS"), (334, "[RFC2818]"), (424, "B.1")):
        pdf.text(x, 114, text, size=10)
    pdf.text(74, 134, "HTTP Authentication-Info and", size=10)
    pdf.text(74, 146, "Proxy-Authentication-Info", size=10)
    pdf.text(334, 134, "[RFC7615]", size=10)
    pdf.text(424, 134, "B.8", size=10)
    pdf.text(72, 170, "Table 1", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "| Title | Reference | See |\n| --- | --- | --- |" in doc.markdown
    assert "| HTTP Over TLS | [RFC2818] | B.1 |" in doc.markdown
    assert (
        "| HTTP Authentication-Info and Proxy-Authentication-Info | [RFC7615] | B.8 |"
        in doc.markdown
    )
    assert "\n\nB.1\n\n" not in doc.markdown
    assert doc.markdown.index("Obsoleted documents") < doc.markdown.index("| Title")
    assert doc.markdown.index("| HTTP Authentication") < doc.markdown.index("Table 1")


def test_fully_ruled_grid_with_stroked_lines_becomes_markdown_table() -> None:
    pdf = PdfBuilder().page()
    for y in (80, 100, 120):
        pdf.line(70, y, 300, y)
    for x in (70, 160, 300):
        pdf.line(x, 80, x, 120)
    pdf.text(74, 94, "Code", size=10)
    pdf.text(164, 94, "Meaning", size=10)
    pdf.text(74, 114, "404", size=10)
    pdf.text(164, 114, "Not Found", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "| Code | Meaning |\n| --- | --- |\n| 404 | Not Found |" in doc.markdown


def test_rules_around_two_column_prose_do_not_make_a_table() -> None:
    pdf = PdfBuilder().page(width=600, height=800)
    for y in (80, 300, 520):
        pdf.line(50, y, 550, y)
    pdf.text(50, 100, "Left column prose starts here.", size=11)
    pdf.text(50, 200, "Left column prose continues.", size=11)
    pdf.text(330, 100, "Right column prose starts.", size=11)
    pdf.text(330, 200, "Right column prose ends.", size=11)
    pdf.text(50, 400, "A closing paragraph under the rule.", size=11)
    doc = read_pdf(resource(pdf.build()))
    assert "|" not in doc.markdown
    assert doc.markdown.index("Left column prose continues") < doc.markdown.index("Right column")


def test_bookmark_matches_heading_whose_ligature_glyph_was_lost() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 72, "2 Defnitions", font="hebo", size=10)
    pdf.text(72, 92, "Terms used in this standard.", size=10)
    pdf.bookmark(1, "2 Definitions", 1, 60)
    doc = read_pdf(resource(pdf.build()))
    assert "# 2 Definitions\n\nTerms used in this standard." in doc.markdown
    assert "Defnitions" not in doc.markdown


def test_named_destination_is_measured_from_the_page_top() -> None:
    # PDFium reports destinations in PDF space, up from the bottom; the outline turns them
    # into distances from the page top. These bookmarks use named destinations (pdf-nist-aes).
    pdf = PdfBuilder().page(width=612, height=792).text(72, 80, "Body", size=10)
    pdf.bookmark(1, "Placed", 1, 71.6).bookmark(1, "Whole page", 1, None)
    with opened(pdf.build()) as source:
        assert not isinstance(source, Rejected)
        placed, whole = source.outline(range(1))
    assert (placed.level, placed.page, round(placed.y or 0, 1)) == (1, 0, 71.6)
    # A destination that fits the whole page has no position to place a heading at.
    assert (whole.page, whole.y) == (0, None)
