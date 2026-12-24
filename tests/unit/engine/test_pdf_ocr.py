"""Scanned PDF pages are read by OCR when this machine has it, and say so when it does not."""

import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from difflib import SequenceMatcher

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf import reader as pdf_module
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.engine.pdf.reader import read_pdf
from hearth.engine.pdf.source import sample_raster
from hearth.output.render import render_document
from hearth.system.spawn import python_executable
from tests.support.pdf_builder import PdfBuilder
from tests.support.platform import SLOW_MACHINE
from tests.support.scanned_pdf import scanned

needs_ocr = pytest.mark.skipif(
    pdf_ocr.unavailable() is not None, reason=f"OCR unavailable: {pdf_ocr.unavailable()}"
)


FIRST = (
    "The court considered the petition filed on 14 March 2024 and the record of the\n"
    "hearing held before the administrative judge. The petitioner argued that the agency\n"
    "applied the wrong standard of review when it denied the application a second time."
)
SECOND = (
    "Accordingly, the petition for review is granted, the order of the Board is vacated,\n"
    "and the case is remanded for further proceedings consistent with this opinion. Each\n"
    "party shall bear its own costs under Rule 39(a)(4)."
)


def resource(body: bytes) -> RawResource:
    url = "https://example.com/decision.pdf"
    return RawResource(url, url, 200, {"content-type": "application/pdf"}, body, datetime.now(UTC))


def decision(pages: int = 1, *, size: float = 11, font: str = "tiro") -> bytes:
    pdf = PdfBuilder()
    for number in range(1, pages + 1):
        pdf.page().text(56, 60, f"Part {number}. Discussion", size=18, font="hebo")
        pdf.text(56, 110, FIRST, size=size, font=font)
        pdf.text(56, 110 + size * 5, SECOND, size=size, font=font)
    return pdf.build()


def body(markdown: str) -> str:
    """Page text with page comments and heading marks removed, whitespace collapsed."""
    text = re.sub(r"<!--.*?-->", " ", markdown)
    return " ".join(re.sub(r"^#+ ", "", text, flags=re.MULTILINE).split())


def similar(text: str, truth: str) -> float:
    return SequenceMatcher(None, " ".join(text.split()), " ".join(truth.split())).ratio()


# Without an engine, or when the engine is stopped by the clock (no Vision needed).


def test_scan_without_ocr_says_ocr_is_unavailable_and_why(monkeypatch) -> None:
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: "it needs macOS")
    doc = pdf_module._parse_pdf(resource(scanned(decision())))
    assert doc.status == "unsupported" and doc.block is not None
    assert doc.block.kind == "pdf_no_text_layer"
    assert doc.block.evidence == (
        "PDF has no extractable text layer; OCR is unavailable: it needs macOS"
    )


def test_mixed_pdf_without_ocr_keeps_its_text_pages_as_before(monkeypatch) -> None:
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: "it needs macOS")
    doc = pdf_module._parse_pdf(resource(scanned(decision(2), pages={1})))
    assert doc.status == "ok"
    assert doc.diagnostics.warnings == ("pdf_pages_without_text",)
    assert "pdf_ocr_pages" not in doc.meta and "(OCR)" not in doc.markdown


def _fake_engine(monkeypatch, answers: list[tuple[OcrLine, ...] | None]) -> list[str]:
    replies = iter(answers)
    warm_ups: list[str] = []
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: None)
    monkeypatch.setattr(pdf_ocr, "recognise", lambda raster, timeout_s: next(replies))
    monkeypatch.setattr(pdf_ocr, "start_warm_up", lambda: warm_ups.append("started"))
    return warm_ups


def test_ocr_out_of_time_returns_the_pages_already_read(monkeypatch) -> None:
    page = (OcrLine("Recognised text of the first scanned page.", (56, 72, 400, 84), 1.0),)
    _fake_engine(monkeypatch, [page, None])
    doc = pdf_module._parse_pdf(resource(scanned(decision(3))))
    assert doc.status == "ok"
    assert doc.diagnostics.warnings == ("pdf_ocr", "pdf_partial", "pdf_time_limit", "thin_content")
    assert doc.meta == {
        "pdf_pages": "3",
        "pdf_first_page": "1",
        "pdf_last_page": "1",
        "pdf_ocr_pages": "1",
    }
    assert doc.markdown == "<!-- page 1 (OCR) -->\n\nRecognised text of the first scanned page."


def test_ocr_out_of_time_on_the_first_page_is_a_timeout_not_a_missing_text_layer(
    monkeypatch,
) -> None:
    warm_ups = _fake_engine(monkeypatch, [None])
    doc = pdf_module._parse_pdf(resource(scanned(decision(2))))
    assert doc.block and "0 pages" in doc.block.evidence and "page 1" in doc.block.suggestion
    assert warm_ups == ["started"]
    assert doc.status == "error" and doc.block is not None
    assert doc.block.kind == "timeout"
    assert doc.error is not None and doc.error.startswith(
        "Text recognition (OCR) of page 1 did not finish before the time limit."
    )


def test_ocr_that_finds_nothing_leaves_the_page_empty(monkeypatch) -> None:
    _fake_engine(monkeypatch, [()])
    doc = pdf_module._parse_pdf(resource(scanned(decision())))
    assert doc.status == "unsupported" and doc.block is not None
    assert doc.block.evidence == "PDF has no extractable text layer; OCR found no text"


@pytest.mark.slow
def test_text_pdf_never_loads_the_ocr_engine() -> None:
    # A text layer must cost what it did before: Vision takes 0.3 s to import.
    code = (
        "import sys\n"
        "from tests.unit.engine.test_pdf_ocr import decision, resource\n"
        "from hearth.engine.pdf.reader import _parse_pdf\n"
        "doc = _parse_pdf(resource(decision(3)))\n"
        "assert doc.status == 'ok', doc\n"
        "print(sorted(m for m in ('Vision', 'Quartz', 'objc') if m in sys.modules))\n"
    )
    run = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, encoding="utf-8"
    )
    assert run.stdout.strip() == "[]"


def test_ocr_note_names_the_pages_and_the_risk() -> None:
    doc = pdf_module._parse_pdf(resource(decision())).model_copy(
        update={"meta": {"pdf_ocr_pages": "2"}}
    )
    doc = doc.model_copy(
        update={"diagnostics": doc.diagnostics.model_copy(update={"warnings": ("pdf_ocr",)})}
    )
    head = render_document(doc).split("--- page content", maxsplit=1)[0]
    assert "Warnings: pdf_ocr" in head
    assert "OCR text: 2 pages read had no usable text layer" in head


@pytest.mark.usefixtures("real_ocr_warm_up")
def test_warm_up_starts_a_process_of_its_own(monkeypatch) -> None:
    started: list[list[str]] = []
    monkeypatch.setattr(pdf_ocr.subprocess, "Popen", lambda command, **_: started.append(command))
    monkeypatch.setattr(pdf_ocr.sys, "platform", "darwin")
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: None)
    pdf_ocr.start_warm_up()
    module = ["-P", "-m", "hearth.engine.pdf.ocr", "300", "warm"]
    assert started == [[python_executable(), *module]]


# With the engine.


@pytest.mark.slow
@pytest.mark.usefixtures("ocr_ready")
def test_blank_scan_read_by_the_worker_is_saved_as_unsupported(tmp_path, monkeypatch) -> None:
    # The worker process reads the page for real: with OCR it finds nothing, without it says so.
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    pdf = PdfBuilder()
    pdf.page()
    doc = read_pdf(resource(pdf.build()))
    assert doc.status == "unsupported"
    assert doc.block.kind == "pdf_no_text_layer"
    assert doc.saved_path and (tmp_path / "out").is_dir()


@pytest.mark.slow
@needs_ocr
@pytest.mark.usefixtures("ocr_ready")
def test_scanned_page_is_read_by_ocr_and_marked() -> None:
    doc = read_pdf(resource(scanned(decision())))
    assert doc.status == "ok", doc.error
    assert doc.diagnostics.warnings == ("pdf_ocr",)
    assert doc.meta == {"pdf_ocr_pages": "1"}
    assert doc.markdown.startswith("<!-- page 1 (OCR) -->\n\n## Part 1. Discussion\n\n")
    assert similar(body(doc.markdown), f"Part 1. Discussion {FIRST} {SECOND}") > 0.98


@pytest.mark.slow
@needs_ocr
@pytest.mark.usefixtures("ocr_ready")
def test_mixed_pdf_reads_the_text_layer_where_it_exists() -> None:
    doc = read_pdf(resource(scanned(decision(2), pages={1})))
    assert doc.status == "ok", doc.error
    assert doc.diagnostics.warnings == ("pdf_ocr",)
    assert "<!-- page 1 -->" in doc.markdown and "<!-- page 2 (OCR) -->" in doc.markdown
    assert doc.meta == {"pdf_ocr_pages": "1"}


@pytest.mark.slow
@needs_ocr
@pytest.mark.usefixtures("ocr_ready")
def test_stamped_scan_is_read_by_ocr_not_by_its_stamp() -> None:
    stamp = "Case 1:23-cv-01234 Document 45 Filed 03/04/24 Page 1 of 1"
    doc = read_pdf(resource(scanned(decision(), stamp=stamp)))
    assert doc.status == "ok", doc.error
    assert "pdf_ocr" in doc.diagnostics.warnings
    assert similar(body(doc.markdown), f"{stamp} Part 1. Discussion {FIRST} {SECOND}") > 0.95


@pytest.mark.slow
@needs_ocr
@pytest.mark.usefixtures("ocr_ready")
def test_two_column_scan_reads_the_left_column_first() -> None:
    pdf = PdfBuilder()
    left = (
        "The left column opens the opinion\nand runs down the page in\nnarrow lines of type. It\n"
        "holds the facts of the case\nand the history of the appeal\nas the parties gave them."
    )
    right = (
        "The right column continues it\nafter the left one ends, as\nany reader would expect. It\n"
        "holds the reasons of the court\nand the order that follows\nfrom them in the end."
    )
    pdf.page().text(56, 80, left, size=10, font="tiro").text(312, 80, right, size=10, font="tiro")
    doc = read_pdf(resource(scanned(pdf.build())))
    assert doc.status == "ok", doc.error
    text = body(doc.markdown)
    assert text.index("left column opens") < text.index("right column continues")


@pytest.mark.slow
@needs_ocr
@pytest.mark.usefixtures("ocr_ready")
@pytest.mark.parametrize(
    ("dpi", "angle", "least"),
    [(300, 0.0, 0.98), (100, 0.0, 0.97), (300, 2.0, 0.97)],
    ids=["300dpi", "100dpi", "rotated-2deg"],
)
def test_scan_quality_variants_read_closely(dpi: float, angle: float, least: float) -> None:
    doc = read_pdf(resource(scanned(decision(size=10), dpi=dpi, angle=angle)))
    assert doc.status == "ok", doc.error
    assert similar(body(doc.markdown), f"Part 1. Discussion {FIRST} {SECOND}") > least


@pytest.mark.slow
@needs_ocr
@pytest.mark.usefixtures("ocr_ready")
def test_long_scan_stops_at_the_time_limit_with_what_was_read() -> None:
    raw = resource(scanned(decision(40), dpi=100))
    # This process's first recognition loads the engine; keep that out of the budget.
    assert pdf_ocr.recognise(sample_raster(pdf_ocr.SAMPLE, 200), 60)
    started = time.monotonic()
    # The worker stops at this budget with the pages it finished. A 5 s budget
    # reads the same partial result more slowly.
    budget = 1.5 * SLOW_MACHINE
    doc = pdf_module._parse_pdf(raw, budget_s=budget)
    assert time.monotonic() - started < budget + 0.5 * SLOW_MACHINE
    assert doc.status == "ok", doc.error
    assert {"pdf_ocr", "pdf_partial", "pdf_time_limit"} <= set(doc.diagnostics.warnings)
    assert 1 <= int(doc.meta["pdf_last_page"]) < 40
    assert doc.meta["pdf_ocr_pages"] == doc.meta["pdf_last_page"]


@needs_ocr
def test_ocr_description_names_the_engine() -> None:
    engine = "Apple Vision (PyObjC " if sys.platform == "darwin" else "Tesseract "
    assert pdf_ocr.describe().startswith(engine)


def test_explicit_pdf_deadline_supersedes_the_default_worker_budget(monkeypatch) -> None:
    monkeypatch.setattr(pdf_module, "PDF_TIMEOUT_S", 0)
    doc = read_pdf(resource(decision()), deadline=time.monotonic() + 5)
    assert doc.ok and "Part 1" in doc.markdown


def test_slow_first_recognition_leaves_the_rest_of_the_budget_for_later_pages(monkeypatch) -> None:
    clock = [0.0]
    received = []
    page = (OcrLine("Read from page image.", (40, 60, 250, 70), 1.0),)
    _fake_engine(monkeypatch, [])
    monkeypatch.setattr(pdf_module.time, "monotonic", lambda: clock[0])

    def recognise(raster, timeout_s):
        received.append(timeout_s)
        clock[0] += 35 if len(received) == 1 else 1
        return page

    monkeypatch.setattr(pdf_ocr, "recognise", recognise)
    doc = pdf_module._parse_pdf(resource(scanned(decision(2))), budget_s=55.5)
    assert received == [55, 20]
    assert doc.meta["pdf_ocr_pages"] == "2"


def test_ocr_timeout_after_a_text_page_names_zero_recognised_and_where_to_continue(
    monkeypatch,
) -> None:
    _fake_engine(monkeypatch, [None])
    doc = pdf_module._parse_pdf(resource(scanned(decision(2), pages={1})))
    head = render_document(doc).split("--- page content", maxsplit=1)[0]
    assert "Part 1" in doc.markdown
    assert "OCR returned text for 0 pages." in head and "first_page=2" in head
