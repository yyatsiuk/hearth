"""PDFs that used to come back with nothing: astral characters, long files, parser crashes."""

import logging
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.pdf import reader as pdf_module
from hearth.engine.pdf.reader import PDF_PAGE_CAP, read_pdf
from hearth.output.render import render_document
from hearth.reading.focus import focused
from tests.support.pdf_builder import PdfBuilder, remapped_text_pdf
from tests.support.platform import posix_processes


def resource(body: bytes) -> RawResource:
    return RawResource(
        "https://example.com/paper.pdf",
        "https://example.com/paper.pdf",
        200,
        {"content-type": "application/pdf"},
        body,
        datetime.now(UTC),
    )


def test_character_beyond_the_basic_plane_is_one_character() -> None:
    # Math fonts map glyphs such as bold eta (U+1D6C8) to a surrogate pair, which PDFium
    # reports as two characters. Left apart they could not be encoded, and the parser died
    # without a result on 34 of 42 papers that failed on 2026-11-17 (pdf-cases parser_failed).
    pdf = remapped_text_pdf(b"where A is the gain", {0x41: "D835DEC8"})
    doc = read_pdf(resource(pdf))
    assert doc.status == "ok", doc.error
    assert "where \U0001d6c8 is the gain" in doc.markdown


def test_lone_surrogate_becomes_the_replacement_character() -> None:
    pdf = remapped_text_pdf(b"value B here", {0x42: "D800"})
    doc = read_pdf(resource(pdf))
    assert doc.status == "ok", doc.error
    assert "value \ufffd here" in doc.markdown


def _fake_parser(monkeypatch, code: str) -> None:
    real_popen = subprocess.Popen

    def parser(*args, **kwargs):
        return real_popen([sys.executable, "-c", code, args[0][4]], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", parser)


def test_parser_crash_reports_its_exception(monkeypatch, caplog) -> None:
    # "exited without a result" hid 30 encoding crashes behind one message; say what died.
    _fake_parser(monkeypatch, "raise MemoryError('page 3 needs more memory')")
    doc = read_pdf(resource(b"%PDF-1.7\n"))
    assert doc.status == "error" and doc.block is not None
    assert doc.block.kind == "invalid_pdf"
    assert doc.error == "PDF parser failed: MemoryError: page 3 needs more memory"
    assert caplog.records[-1].args == ("invalid_pdf", 1, "example.com")
    assert "invalid_pdf, exit 1" in caplog.text
    assert "page 3 needs more memory" not in caplog.text


@posix_processes
def test_parser_killed_by_a_signal_says_so(monkeypatch) -> None:
    _fake_parser(monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    doc = read_pdf(resource(b"%PDF-1.7\n"))
    assert doc.status == "error" and doc.block is not None
    assert doc.block.kind == "parser_killed"
    assert doc.error == "PDF parser was killed by SIGKILL (the system may be short of memory)"


def _numbered_pages(count: int) -> bytes:
    pdf = PdfBuilder()
    for number in range(1, count + 1):
        pdf.page().text(72, 72, f"Text on page {number}.")
    return pdf.build()


def test_long_pdf_returns_its_opening_pages_with_the_page_range() -> None:
    # 165 PDFs over the old 500-page refusal came back with nothing on 2026-11-17.
    doc = read_pdf(resource(_numbered_pages(PDF_PAGE_CAP + 3)))
    assert doc.status == "ok", doc.error
    assert doc.diagnostics.warnings == ("pdf_partial",)
    assert doc.meta == {
        "pdf_pages": str(PDF_PAGE_CAP + 3),
        "pdf_first_page": "1",
        "pdf_last_page": str(PDF_PAGE_CAP),
    }
    assert doc.stats.pages == PDF_PAGE_CAP
    assert f"<!-- page {PDF_PAGE_CAP} -->\n\nText on page {PDF_PAGE_CAP}." in doc.markdown
    assert f"Text on page {PDF_PAGE_CAP + 1}." not in doc.markdown


@pytest.mark.slow
def test_a_query_searches_past_the_page_window() -> None:
    # A question about a 480-page programme was answered from pages 1-300; every page naming
    # its route and county was past 300 (2026-11-30).
    answer = PDF_PAGE_CAP + 8
    pdf = PdfBuilder()
    for number in range(1, PDF_PAGE_CAP + 13):
        line = "Route 917 pavement in Bay County is rehabilitated." if number == answer else ""
        pdf.page().text(72, 72, line or f"Text on page {number}.")
    raw = resource(pdf.build())
    query = "Bay County Route 917 rehabilitate pavement"
    with focused(query, 30_000):
        doc = from_raw(raw)
    assert doc is not None and doc.status == "ok", doc and doc.error
    assert doc.stats.pages == PDF_PAGE_CAP + 12 and doc.meta == {"pdf_search": "true"}
    assert "pdf_partial" not in doc.diagnostics.warnings
    reply = render_document(doc, 30_000, query=query)
    assert "Route 917 pavement in Bay County is rehabilitated." in reply
    assert "Partial PDF" not in reply
    # Without a query the read keeps its window and says where to continue.
    window = from_raw(raw)
    assert window is not None and window.meta["pdf_last_page"] == str(PDF_PAGE_CAP)
    assert "Route 917" not in window.markdown
    assert f"Continue with first_page={PDF_PAGE_CAP + 1}." in render_document(window)


def test_first_page_reads_a_later_window_with_true_page_numbers() -> None:
    doc = read_pdf(resource(_numbered_pages(PDF_PAGE_CAP + 3)), first_page=PDF_PAGE_CAP + 2)
    assert doc.status == "ok", doc.error
    assert doc.meta["pdf_first_page"] == str(PDF_PAGE_CAP + 2)
    assert doc.meta["pdf_last_page"] == str(PDF_PAGE_CAP + 3)
    assert doc.markdown.startswith(f"<!-- page {PDF_PAGE_CAP + 2} -->\n\nText on page")
    assert "Text on page 1." not in doc.markdown
    assert doc.diagnostics.warnings == ("pdf_partial", "thin_content")


def test_short_pdf_read_whole_carries_no_page_range() -> None:
    doc = read_pdf(resource(_numbered_pages(3)))
    assert doc.diagnostics.warnings == ("thin_content",) and doc.meta == {}


def test_first_page_past_the_end_is_an_error_naming_the_page_count() -> None:
    doc = read_pdf(resource(_numbered_pages(3)), first_page=4)
    assert doc.status == "error" and doc.block is not None
    assert doc.block.kind == "pdf_page_range"
    assert doc.error == "first_page 4 is past the end; the PDF has 3 pages"


def test_parse_stops_before_the_time_limit_and_keeps_the_pages_read(monkeypatch) -> None:
    # A dense 487-page report needed 67 s, so the whole read timed out and returned nothing.
    clock = iter(range(0, 10_000, 3))
    monkeypatch.setattr(pdf_module.time, "monotonic", lambda: float(next(clock)))
    raw = resource(_numbered_pages(5))
    # Each call advances 3 s: the read stops once two slowest pages no longer fit 10 s.
    doc = pdf_module._parse_pdf(raw, budget_s=10.5)
    assert doc.status == "ok"
    assert doc.diagnostics.warnings == ("pdf_partial", "pdf_time_limit", "thin_content")
    assert doc.meta == {"pdf_pages": "5", "pdf_first_page": "1", "pdf_last_page": "1"}
    assert "Text on page 1." in doc.markdown and "page 2." not in doc.markdown


@pytest.mark.slow
def test_a_query_that_finishes_inside_one_window_produces_the_ordinary_copy() -> None:
    raw = resource(_numbered_pages(2))
    with focused("page", 1000):
        searched = from_raw(raw)
    window = from_raw(raw)
    assert searched and window and searched.ok and window.ok
    assert searched.markdown == window.markdown and searched.meta == window.meta


@pytest.mark.parametrize(
    ("notice", "expected_args"),
    [
        (
            b"PDF font inspection disabled on page 3 (PdfReadError); using PDFium glyphs\n",
            (3, "PdfReadError"),
        ),
        (  # as the worker writes it on Windows
            b"PDF font inspection disabled on page 3 (PdfReadError); using PDFium glyphs\r\n",
            (3, "PdfReadError"),
        ),
        (b"private provider output\xff", ()),
        (b"PDF font inspection disabled on page 3 (Bad/path); using PDFium glyphs\n", ()),
        (b"PDF font inspection disabled on page 3 (PdfReadError); using PDFium glyphs\nextra", ()),
    ],
)
def test_worker_font_notice_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    notice: bytes,
    expected_args: tuple[object, ...],
) -> None:
    _fake_parser(
        monkeypatch,
        "import sys,pathlib; "
        f"(pathlib.Path(sys.argv[1])/'font-warning.txt').write_bytes({notice!r})",
    )
    read_pdf(resource(b"%PDF-1.7\n"))
    record = caplog.records[0]
    expected = notice.decode().rstrip() if expected_args else "Unrecognized PDF worker font warning"
    assert (record.getMessage(), record.args) == (expected, expected_args)


@pytest.mark.parametrize("url", [r"https://host.test\private\p", "https://user:pa/ss@host.test/p"])
def test_parser_failure_with_malformed_authority_omits_host(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, url: str
) -> None:
    _fake_parser(monkeypatch, "raise MemoryError('private')")
    doc = read_pdf(replace(resource(b"%PDF-1.7"), url=url))
    assert doc.status == "error"
    assert caplog.records[-1].args == ("invalid_pdf", 1, "")


@pytest.mark.parametrize(
    ("count", "messages"),
    [
        ("2", ["PDF OCR returned text for 2 pages"]),
        ("0", ["PDF OCR returned text for 0 pages"]),
        ("private lookup", []),
    ],
)
def test_parent_logs_only_numeric_ocr_page_count(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    count: str,
    messages: list[str],
) -> None:
    raw = resource(b"%PDF")
    doc = pdf_module._base(raw).model_copy(update={"meta": {"pdf_ocr_pages": count}})
    _fake_parser(
        monkeypatch,
        "import pathlib, sys; "
        f"(pathlib.Path(sys.argv[1])/'document.json').write_text({doc.model_dump_json()!r})",
    )
    with caplog.at_level(logging.INFO, logger=pdf_module.__name__):
        assert read_pdf(raw) == doc
    assert [r.getMessage() for r in caplog.records if r.name == pdf_module.__name__] == messages
