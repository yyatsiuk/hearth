import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from reportlab.pdfbase.pdfmetrics import stringWidth

from hearth.engine.direct.client import RawResource
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf import reader
from hearth.engine.pdf.reader import read_pdf
from tests.support.pdf_builder import PdfBuilder
from tests.support.platform import posix_modes


def resource(body: bytes) -> RawResource:
    return RawResource(
        url="https://example.com/paper.pdf",
        final_url="https://example.com/paper.pdf",
        status=200,
        headers={"content-type": "application/pdf"},
        body=body,
        fetched_at=datetime.now(UTC),
    )


def test_late_painted_words_that_align_across_lines_fill_both_sentences() -> None:
    pdf = PdfBuilder().page()
    insert = 50 + stringWidth("Clients", "Helvetica", 10) + 2.5
    rows = ((100, "NEVER", "retry terms."), (112, "OFTEN", "close streams."))
    for y, word, suffix in rows:
        pdf.text(50, y, "Clients", size=10)
        pdf.text(insert + stringWidth(word, "Helvetica-Bold", 10) + 2.5, y, suffix, size=10)
    for y, word, _ in rows:
        pdf.text(insert, y, word, size=10, font="hebo")
    doc = read_pdf(resource(pdf.build()))
    assert "Clients NEVER retry terms. Clients OFTEN close streams." in doc.markdown


def test_two_column_reading_order_headings_and_hyphenation() -> None:
    pdf = PdfBuilder()
    pdf.page(width=600, height=800)
    pdf.text(50, 50, "Paper title", size=24)
    pdf.text(50, 100, "Left first paragraph.\nA hyphen-\nated word.", size=11)
    pdf.text(50, 200, "Left second paragraph.", size=11)
    pdf.text(330, 100, "Right first paragraph.", size=11)
    pdf.text(330, 200, "Right second paragraph.", size=11)
    doc = read_pdf(resource(pdf.build()))
    assert doc.status == "ok"
    assert "# Paper title" in doc.markdown
    assert doc.markdown.index("Left second") < doc.markdown.index("Right first")
    assert "hyphenated word" in doc.markdown
    assert "<!-- page 1 -->" in doc.markdown and doc.stats.pages == 1


def test_no_text_layer_is_saved_as_unsupported(tmp_path, monkeypatch) -> None:
    # In process with an engine that finds nothing: what is checked is the saved result, not
    # macOS text recognition. The same page read by the worker is in test_pdf_ocr.py.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: None)
    monkeypatch.setattr(pdf_ocr, "recognise", lambda raster, timeout_s: ())
    pdf = PdfBuilder()
    pdf.page()
    doc = reader._parse_pdf(resource(pdf.build()))
    assert doc.status == "unsupported"
    assert doc.block.kind == "pdf_no_text_layer"
    assert doc.saved_path and (tmp_path / "out").is_dir()


def test_pdf_preserves_monospaced_code_and_does_not_promote_math_to_headings() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "A paragraph describing the calculation below.", size=11)
    pdf.text(
        72, 110, "double probability(double q) {\n    return 1.0 - q;\n}", size=10, font="cour"
    )
    pdf.text(72, 190, "q = p + z", size=18)
    content = pdf.build()
    doc = read_pdf(resource(content))
    assert "```\ndouble probability(double q) {\n    return 1.0 - q;\n}\n```" in doc.markdown
    assert "# q = " not in doc.markdown


def test_numbered_heading_grouped_with_paragraph_is_separate() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "2", font="hebo", size=12)
    pdf.text(90, 72, "Replication", font="hebo", size=12)
    pdf.text(72, 85, "The first paragraph follows the section title.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "## 2 Replication\n\nThe first paragraph" in doc.markdown


def test_positioned_rows_keep_fields_and_multiline_descriptions() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "Arguments:", font="hebo", size=10)
    pdf.text(72, 84, "term", font="hebo", size=10)
    pdf.text(160, 84, "candidate term", size=10)
    pdf.text(72, 96, "lastIndex", font="hebo", size=10)
    pdf.text(160, 96, "index of the last", size=10)
    pdf.text(160, 108, "log entry", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "| term | candidate term |" in doc.markdown
    assert "| lastIndex | index of the last log entry |" in doc.markdown


def test_list_markers_separate_items_from_following_prose() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "1. First item continues", size=10)
    pdf.text(85, 84, "on another line.", size=10)
    pdf.text(72, 96, "2. Second item.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "1. First item continues on another line.\n2. Second item." in doc.markdown


def test_list_continuation_joins_line_broken_word() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "1. A descrip-", size=10)
    pdf.text(85, 84, "tion continues.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "1. A description continues." in doc.markdown


def test_bullet_hierarchy_and_following_paragraph_are_separate() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "1. Parent item:", size=10)
    pdf.text(84, 84, "1. Nested item", size=10)
    pdf.text(72, 96, "2. Next item.", size=10)
    pdf.text(72, 108, "A following paragraph.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert (
        "1. Parent item:\n   1. Nested item\n2. Next item.\n\nA following paragraph."
        in doc.markdown
    )


def test_unindented_hyphenated_list_continuation_is_joined() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "1. A descrip-", size=10)
    pdf.text(72, 84, "tion continues.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "1. A description continues." in doc.markdown


def test_table_rows_with_adjacent_styled_spans_across_blocks() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "Arguments:", font="hebo", size=10)
    pdf.text(72, 84, "term", font="hebo", size=10)
    pdf.text(154, 84, "leader term", size=10)
    pdf.text(72, 96, "sender", font="hebo", size=10)
    pdf.text(154, 96, "sender identity", size=10)
    pdf.text(72, 108, "lastRecordIndex", font="hebo", size=10)
    pdf.text(154, 108, "description of the long field", size=10)
    pdf.text(154, 130, "continued here", size=10)
    pdf.text(72, 142, "nextField", font="hebo", size=10)
    pdf.text(154, 142, "another description", size=10)
    pdf.text(72, 166, "Results:", font="hebo", size=10)
    pdf.text(72, 178, "term", font="hebo", size=10)
    pdf.text(160, 178, "updated term", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "| lastRecordIndex | description of the long field continued here |" in doc.markdown
    assert "| nextField | another description |" in doc.markdown
    assert "| term | updated term |" in doc.markdown


def test_unindented_list_continuation_without_hyphen_is_joined() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(72, 72, "1. This item wraps to a", size=10)
    pdf.text(72, 84, "second line for the reader.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "1. This item wraps to a second line for the reader." in doc.markdown


def test_subpoint_font_size_does_not_crash_list_extraction() -> None:
    pdf = PdfBuilder()
    pdf.page()
    pdf.text(20, 20, "1. Tiny type", size=0.1)
    doc = read_pdf(resource(pdf.build()))
    assert doc.status == "ok", doc.error
    assert "Tiny type" in doc.markdown


def test_whitespace_only_text_object_still_separates_words() -> None:
    # PDFium leaves a text object holding only a space out of its text; the gap after it is
    # too narrow to read as a space by position, so the object itself must (pdf-nist-aes).
    left = stringWidth("{57}", "Helvetica", 10)
    pdf = PdfBuilder().page()
    pdf.text(72, 72, "{57}", size=10)
    pdf.text(72 + left, 72, " ", size=10, font="tiro")
    pdf.text(72 + left + 1.0, 72, "+{83} is the sum of the two bytes.", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "{57} +{83} is the sum" in doc.markdown


def test_fixed_width_runs_of_spaces_keep_their_columns() -> None:
    # PDFium keeps only the first space of a run (RFC 9110 ABNF "Expect =      #expectation").
    pdf = PdfBuilder().page()
    pdf.text(72, 72, "The grammar for the field follows.", size=10)
    pdf.text(72, 100, "  Expect =      #expectation\n  other  = token", size=10, font="cour")
    doc = read_pdf(resource(pdf.build()))
    assert "  Expect =      #expectation\n  other  = token" in doc.markdown


def test_bold_field_close_to_its_value_still_reads_as_a_row() -> None:
    # A long field name leaves its value within a word gap, so both share one line (pdf-raft).
    pdf = PdfBuilder().page()
    pdf.text(72, 72, "Arguments:", font="hebo", size=10)
    pdf.text(72, 84, "term", font="hebo", size=10)
    pdf.text(160, 84, "leader term", size=10)
    width = stringWidth("lastIncludedIndex", "Helvetica-Bold", 10)
    pdf.text(72, 96, "lastIncludedIndex", font="hebo", size=10)
    pdf.text(72 + width + 4, 96, "the snapshot replaces entries", size=10)
    doc = read_pdf(resource(pdf.build()))
    assert "| term | leader term |" in doc.markdown
    assert "| lastIncludedIndex | the snapshot replaces entries |" in doc.markdown


@posix_modes
@pytest.mark.slow
@pytest.mark.usefixtures("ocr_ready")
def test_saved_pdf_and_parser_work_files_are_private(monkeypatch, tmp_path) -> None:
    home = tmp_path / "new-home"
    monkeypatch.setenv("HEARTH_HOME", str(home))
    original_wait = reader._wait_for_parser
    work_files = {}

    def finish(process, deadline):
        original_wait(process, deadline)
        work = next((home / "run" / "pdf").iterdir())
        work_files.update({p.name: stat.S_IMODE(p.stat().st_mode) for p in work.iterdir()})

    monkeypatch.setattr(reader, "_wait_for_parser", finish)
    raw = resource(PdfBuilder().page().build())
    previous = os.umask(0o022)
    try:
        doc = read_pdf(raw)
    finally:
        os.umask(previous)
    assert doc.saved_path
    saved = Path(doc.saved_path)
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    saved.chmod(0o644)  # An artifact produced before private creation.
    assert reader.save_bytes(raw, ".pdf") == saved
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    for folder in (home, home / "out", home / "run", home / "run" / "pdf"):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert {"document.json", "input.bin", "input.json", "stderr.txt"} <= work_files.keys()
    assert set(work_files.values()) == {0o600}
