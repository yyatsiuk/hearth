"""macOS can throw away its prepared recognition model: the daemon warms it at every start."""

import json
import os
import subprocess
import sys

import pytest

from hearth.config import Settings, paths
from hearth.daemon.app import create_app
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf import reader as pdf_module
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.system.locks import try_lock
from tests.support.pdf_builder import PdfBuilder
from tests.support.scanned_pdf import scanned
from tests.unit.engine.test_pdf_ocr import needs_ocr, resource


def _lines(*paragraphs: str) -> tuple[OcrLine, ...]:
    return tuple(
        OcrLine(line, (0, 0, 1, 1), 1.0) for text in paragraphs for line in text.split("\n")
    )


def _warm(monkeypatch: pytest.MonkeyPatch, *answers) -> list[float]:
    asked: list[float] = []
    queue = list(answers)
    monkeypatch.setattr(pdf_ocr.os, "nice", lambda _: None, raising=False)
    monkeypatch.setattr(pdf_ocr, "recognise_now", lambda _, t: asked.append(t) or queue.pop(0))
    pdf_ocr.run_warm_up(1)
    return asked


def _logged() -> list[dict[str, object]]:
    log = paths().log_file
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_the_warm_up_reads_a_page_of_several_paragraphs_once(monkeypatch) -> None:
    assert len(pdf_ocr.WARM_PARAGRAPHS) >= 3
    assert len(_warm(monkeypatch, _lines(*pdf_ocr.WARM_PARAGRAPHS))) == 1
    assert _logged() == []


@pytest.mark.parametrize("second_is_whole", [True, False])
def test_a_missing_paragraph_is_logged_by_count_and_tried_once_more(
    monkeypatch, second_is_whole: bool
) -> None:
    whole = _lines(*pdf_ocr.WARM_PARAGRAPHS)
    part = _lines(*pdf_ocr.WARM_PARAGRAPHS[1:])
    asked = _warm(monkeypatch, part, whole if second_is_whole else part, whole)
    assert len(asked) == 2
    rows = _logged()
    assert [row["attempt"] for row in rows] == ([1] if second_is_whole else [1, 2])
    total = len(pdf_ocr.WARM_PARAGRAPHS)
    assert rows[0]["operation"] == "ocr_warm_up" and rows[0]["kind"] == "missing_paragraphs"
    assert (rows[0]["paragraphs"], rows[0]["found"]) == (total, total - 1)
    assert set(rows[0]) == {
        "time",
        "operation",
        "status",
        "kind",
        "attempt",
        "paragraphs",
        "found",
        "lines",
    }


def test_a_recognition_that_ran_out_of_time_is_not_tried_again(monkeypatch) -> None:
    assert len(_warm(monkeypatch, None, None)) == 1


def test_two_warm_ups_never_run_at_once(monkeypatch) -> None:
    lock = paths().home / "run" / "ocr-warm-up.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w", encoding="utf-8") as held:
        assert try_lock(held)
        assert _warm(monkeypatch) == []


def test_the_warm_up_runs_at_low_priority(monkeypatch) -> None:
    lowered: list[int] = []
    monkeypatch.setattr(pdf_ocr.sys, "platform", "darwin")
    monkeypatch.setattr(pdf_ocr.os, "nice", lowered.append, raising=False)
    monkeypatch.setattr(pdf_ocr, "recognise_now", lambda *_: None)
    pdf_ocr.run_warm_up(1)
    assert lowered == [10]


@pytest.mark.slow
@needs_ocr
@pytest.mark.skipif(sys.platform != "darwin", reason="the warm-up is macOS only")
@pytest.mark.usefixtures("ocr_ready")
def test_apple_vision_returns_every_warm_up_paragraph() -> None:
    lines = pdf_ocr.recognise(pdf_ocr.sample_raster(pdf_ocr.WARM_PAGE, pdf_ocr.OCR_DPI), 120)
    assert lines is not None
    assert pdf_ocr.paragraphs_back(lines) == len(pdf_ocr.WARM_PARAGRAPHS)


def _start(monkeypatch, platform: str, missing: str | None) -> list[list[str]]:
    started: list[list[str]] = []
    monkeypatch.setattr(pdf_ocr.subprocess, "Popen", lambda command, **_: started.append(command))
    monkeypatch.setattr(pdf_ocr.sys, "platform", platform)
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: missing)
    pdf_ocr.start_warm_up()
    return started


@pytest.mark.usefixtures("real_ocr_warm_up")
@pytest.mark.parametrize(
    ("platform", "missing"),
    [("linux", None), ("win32", "needs macOS"), ("darwin", "run uv sync")],
)
def test_no_warm_up_where_apple_recognition_is_not_used(monkeypatch, platform, missing) -> None:
    assert _start(monkeypatch, platform, missing) == []


@pytest.mark.usefixtures("real_ocr_warm_up")
def test_tests_never_start_a_warm_up_process(monkeypatch) -> None:
    monkeypatch.setenv(pdf_ocr.NO_WARM_UP, "1")
    assert _start(monkeypatch, "darwin", None) == []


async def test_the_service_starts_it_at_every_start(no_detached_ocr_warm_up) -> None:
    for _ in range(2):
        app = create_app(Settings(), lambda: None)
        async with app.router.lifespan_context(app):
            pass
    assert no_detached_ocr_warm_up == ["started", "started"]


def test_starting_it_loads_no_recognition_framework() -> None:
    code = """
import sys
from hearth.engine.pdf import ocr
ocr.start_warm_up()
print(sorted({"Vision", "Quartz", "objc"} & set(sys.modules)))
"""
    run = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        encoding="utf-8",
        check=True,
        env=os.environ,
    )
    assert run.stdout.strip() == "[]"


@pytest.mark.parametrize(("platform", "hint"), [("darwin", True), ("linux", False)])
def test_a_timed_out_scan_on_a_mac_says_it_may_be_preparing(
    monkeypatch, platform: str, hint: bool
) -> None:
    monkeypatch.setattr(pdf_module.sys, "platform", platform)
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: None)
    monkeypatch.setattr(pdf_ocr, "recognise", lambda *_: None)
    pdf = PdfBuilder()
    pdf.page().text(56, 60, "A scanned page")
    doc = pdf_module._parse_pdf(resource(scanned(pdf.build())))
    assert doc.block is not None and doc.block.kind == "timeout" and doc.error is not None
    said = "The Mac may be preparing its text recognition; a second try in about a minute"
    assert (said in doc.error) is hint
    assert ("about a minute" in doc.block.suggestion) is hint
    assert "page 1" in doc.block.suggestion
