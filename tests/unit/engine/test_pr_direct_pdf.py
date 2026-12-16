"""Regressions for malformed PDFs, page-cap limits and parser subprocess timeouts."""

import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.pdf.reader import PDF_PAGE_CAP, read_pdf
from tests.support.pdf_builder import PdfBuilder, remapped_text_pdf


def resource(body: bytes) -> RawResource:
    return RawResource(
        "https://example.com/file.pdf",
        "https://example.com/file.pdf",
        200,
        {"content-type": "application/pdf"},
        body,
        datetime.now(UTC),
    )


def test_item13_truncated_pdf_is_error_with_parser_reason(tmp_path, monkeypatch) -> None:
    # Was: PyMuPDF's is_repaired flag rejected the file. PDFium has no such flag and rebuilds a
    # broken cross-reference table, so a cut-short file is now refused by its missing %%EOF.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    complete = PdfBuilder().page().text(72, 72, "A complete page of text.").build()
    malformed = complete[: complete.index(b"xref")]
    document = read_pdf(resource(malformed))
    assert document.status == "error"
    assert document.error and "PDF" in document.error
    assert document.block is not None and document.block.kind == "invalid_pdf"
    assert "truncated" in document.error.lower()


@pytest.mark.parametrize(
    "ending",
    [b"startxref\n{offset}\n%%EO", b"startxref\n{offset}\n%%EO\n", b"startxref\n{offset}\n"],
)
def test_complete_pdf_with_a_damaged_end_marker_is_read(tmp_path, monkeypatch, ending) -> None:
    # A publisher's factsheets (2026-12-08) arrive whole, matching Content-Length, but end
    # "%%EO": the trailer and startxref are intact, so nothing after them was lost.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    complete = PdfBuilder().page().text(72, 72, "A complete factsheet page.").build()
    start = complete.rindex(b"startxref")
    offset = complete[start:].split()[1]
    damaged = complete[:start] + ending.replace(b"{offset}", offset)
    document = read_pdf(resource(damaged))
    assert document.status == "ok", document.error
    assert "A complete factsheet page." in document.markdown


def test_pdf_cut_inside_its_trailer_is_still_truncated(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    complete = PdfBuilder().page().text(72, 72, "A complete page of text.").build()
    cut = complete[: complete.rindex(b"startxref") - 3]
    document = read_pdf(resource(cut))
    assert document.status == "error"
    assert document.error and "truncated" in document.error.lower()


def test_html_served_as_pdf_is_invalid(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    document = read_pdf(resource(b"<!doctype html><title>Not found</title><p>Gone</p>"))
    assert document.status == "error"
    assert document.block is not None and document.block.kind == "invalid_pdf"


@pytest.mark.parametrize(
    ("filename", "fault"),
    [
        ("pypdf.py", "raise ImportError('inspection unavailable')"),
        pytest.param(
            "sitecustomize.py",
            "from pypdf import _cmap\ndel _cmap.get_encoding",
            marks=pytest.mark.slow,
        ),
    ],
)
def test_missing_font_inspector_keeps_pdfium_text_and_logs_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    filename: str,
    fault: str,
) -> None:
    (tmp_path / filename).write_text(fault, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
    body = remapped_text_pdf(b"1\xb13", {177: "00B1"}, encoding=b"/StandardEncoding")
    document = read_pdf(resource(body))
    assert document.status == "ok", document.error
    assert "1±3" in document.markdown
    assert len([msg for msg in caplog.messages if "font inspection disabled" in msg]) == 1


def test_complete_pdf_with_broken_xref_offsets_is_read(tmp_path, monkeypatch) -> None:
    # A complete file whose xref offsets are wrong is recoverable; PDFium rebuilds the table
    # and reads it. PyMuPDF's is_repaired check used to refuse these as invalid_pdf.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    body = PdfBuilder().page().text(72, 72, "Recoverable text survives a bad xref.").build()
    start = body.rindex(b"startxref")
    damaged = body[:start] + b"startxref\n9\n%%EOF\n"
    document = read_pdf(resource(damaged))
    assert document.status == "ok", document.error
    assert "Recoverable text survives a bad xref." in document.markdown


def test_password_protected_pdf_is_saved_as_unsupported(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    body = PdfBuilder().page().text(72, 72, "Secret text.").build(password="open-sesame")
    document = read_pdf(resource(body))
    assert document.status == "unsupported"
    assert document.block is not None and document.block.kind == "pdf_encrypted"
    assert document.saved_path


def test_item13_pdf_page_cap_bounds_work(tmp_path, monkeypatch) -> None:
    # Was: a PDF over the cap was refused. Now only its first PDF_PAGE_CAP pages are read.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    pdf = PdfBuilder()
    for number in range(1, PDF_PAGE_CAP + 2):
        pdf.page().text(72, 72, f"Text on page {number}.")
    document = read_pdf(resource(pdf.build()))
    assert document.status == "ok"
    assert document.stats.pages == PDF_PAGE_CAP
    assert f"Text on page {PDF_PAGE_CAP}." in document.markdown
    assert f"Text on page {PDF_PAGE_CAP + 1}." not in document.markdown


def test_item13_timeout_kills_and_reaps_parser_process(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    real_popen = subprocess.Popen
    children = []

    def slow_parser(*args, **kwargs):
        child = real_popen([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", slow_parser)
    start = time.monotonic()
    document = read_pdf(resource(b"%PDF-1.7\n"), deadline=start + 0.5)
    assert document.status == "error" and document.block is not None
    assert document.block.kind == "timeout"
    assert children and all(child.poll() is not None for child in children)
    assert time.monotonic() - start < 1.5
