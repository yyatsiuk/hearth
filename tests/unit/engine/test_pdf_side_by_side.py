"""Copies of the PDF parser lay out a long file; the document stays what one parser reads."""

import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.pdf import reader
from hearth.engine.pdf import side_by_side as module

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot copy a process")

# Each case runs in a process of its own, as the parser does: a copy of the test runner, with its
# threads, could hang. `compare` reads one file without and with copies and prints what differs.
_SETUP = """
import json, os, sys, time
from datetime import UTC, datetime
from hearth.engine.direct.client import RawResource
from hearth.engine.pdf import ocr, reader, side_by_side
from hearth.engine.pdf.source import PdfSource
from tests.support.pdf_builder import PdfBuilder
from tests.support.scanned_pdf import scanned

PARSER = os.getpid()
LINE = "The harbour ledger lists each vessel, its berth, tonnage and cargo for the season."
own, forks = [], []  # Pages the parser read itself; copies started.
real_page, real_fork = PdfSource.page, os.fork

def page(source, number):
    own.append(number)
    return real_page(source, number)

def fork():
    child = real_fork()
    forks.append(child)
    return child

PdfSource.page, os.fork = page, fork
reader.copies = lambda *_: 3

def book(pages):
    pdf = PdfBuilder()
    for n in range(1, pages + 1):
        pdf.page().text(56, 60, f"Chapter {n}. Accounts", size=18, font="hebo")
        for row in range(6):
            pdf.text(56, 100 + row * 13, f"{LINE} Entry {n}-{row}.", size=9)
        for row in range(4):  # A table that goes on from page to page.
            for column, value in enumerate(("Berth", f"{n}{row}", f"{n * row}.5")):
                pdf.text(60 + column * 120, 220 + row * 16, value, size=9)
        pdf.link(56, 90, 200, 110, f"https://example.com/{n}")
        if n % 3 == 1:
            pdf.bookmark(1 if n % 2 else 2, f"Chapter {n}. Accounts", n, 40)
    return pdf.build()

def parse(body, spread, budget_s=60):
    own.clear(), forks.clear()
    url = "https://example.com/ledger.pdf"
    kind = {"content-type": "application/pdf"}
    raw = RawResource(url, url, 200, kind, body, datetime(2026, 1, 1, tzinfo=UTC))
    started = time.monotonic()
    doc = reader._parse_pdf(raw, 1, budget_s, searching=True, spread=spread)
    return doc, sorted(own), len(forks), time.monotonic() - started

def compare(body):
    alone, _, none, _ = parse(body, False)
    doc, read_here, started, _ = parse(body, True)
    left = 0
    try:
        while os.waitpid(-1, os.WNOHANG): left += 1
    except ChildProcessError:
        pass
    print(json.dumps({"same": doc == alone, "status": doc.status, "error": doc.error,
                      "pages": doc.stats and doc.stats.pages, "own": read_here,
                      "forks": [none, started], "left": left}))
"""


def _run(case: str) -> dict[str, object]:
    done = subprocess.run(
        [sys.executable, "-c", _SETUP + textwrap.dedent(case)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result: dict[str, object] = json.loads(done.stdout.splitlines()[-1])
    return result


def test_the_document_is_the_same_and_the_parser_lays_out_no_page_itself() -> None:
    result = _run("compare(book(11))")
    assert result == {
        "same": True,
        "status": "ok",
        "pages": 11,
        "error": None,
        "own": [],
        "forks": [0, 3],
        "left": 0,
    }


def test_the_parser_reads_a_scanned_page_itself() -> None:
    result = _run("compare(scanned(book(8), pages={4}))")
    assert result["same"] and result["own"] == [4]


def test_the_pages_of_a_copy_that_died_are_read_by_the_parser() -> None:
    result = _run("""
        real_laid = reader._laid
        def laid(page, marks):
            if os.getpid() != PARSER and any("Chapter 5." in b.text for b in page.blocks):
                os.abort()
            return real_laid(page, marks)
        reader._laid = laid
        compare(book(12))
    """)
    # Page 5 is the second copy's; it gave page 2 and nothing after it.
    assert result["same"] and result["own"] == [4, 7, 10] and result["left"] == 0


def test_a_page_that_cannot_be_read_ends_the_read_with_the_same_error() -> None:
    result = _run("""
        from pypdfium2 import PdfiumError
        def broken(source, number):
            if number == 6:
                raise PdfiumError("Failed to load page.")
            return page(source, number)
        PdfSource.page = broken
        compare(book(9))
    """)
    assert result["same"] and result["status"] == "error"
    assert "Failed to load page" in str(result["error"])


def test_failed_font_inspection_is_left_to_the_parser_which_says_so_once() -> None:
    result = _run("""
        import logging
        said = []
        handler = logging.Handler()
        handler.emit = lambda record: said.append(record.getMessage())
        logging.getLogger("hearth.engine.pdf.source").addHandler(handler)
        def failing(source, number):
            if number >= 3 and not source._font_inspection_failed:
                source._font_inspection_failed = True
                logging.getLogger("hearth.engine.pdf.source").warning("inspection failed")
            return page(source, number)
        PdfSource.page = failing
        doc, read_here, _, _ = parse(book(9), True)
        print(json.dumps({"own": read_here, "said": said, "pages": doc.stats.pages}))
    """)
    assert result == {"own": [3, 4, 5, 6, 7, 8], "said": ["inspection failed"], "pages": 9}


def test_a_copy_that_hangs_ends_the_read_in_time_with_the_pages_before_it() -> None:
    result = _run("""
        def slow(source, number):
            if number == 7:
                time.sleep(30)
            return page(source, number)
        PdfSource.page = slow
        doc, _, _, seconds = parse(book(12), True, budget_s=2)
        warnings = doc.diagnostics.warnings
        print(json.dumps({"pages": doc.stats.pages, "warnings": warnings, "seconds": seconds}))
    """)
    assert result["pages"] == 7 and "pdf_time_limit" in str(result["warnings"])
    assert float(str(result["seconds"])) < 5


def test_waiting_for_the_first_page_does_not_end_the_read_early() -> None:
    # On a busy machine the copies take seconds to start. Counted as parsing time, that wait
    # said no second page would fit, and 301 pages ended as one (load 80, 2026-12-24).
    result = _run("""
        def slow_start(source, number):
            if number == 0:
                time.sleep(1.5)
            return page(source, number)
        PdfSource.page = slow_start
        doc, _, _, _ = parse(book(12), True, budget_s=4)
        print(json.dumps({"pages": doc.stats.pages, "warnings": doc.diagnostics.warnings}))
    """)
    assert result == {"pages": 12, "warnings": []}


@pytest.mark.parametrize("recognised", [False, True])
def test_waiting_for_a_page_a_copy_leaves_to_the_parser_does_not_either(recognised: bool) -> None:
    # The cover is a scan: its copy is late and then hands it back.
    result = _run(f"""
        ocr.unavailable = lambda: None if {recognised} else "off for this test"
        reader.recognise_page = lambda *_: (612, 792, (ocr.OcrLine(LINE, (56, 60, 500, 72), 1),))
        def slow_start(source, number):
            if number == 0 and os.getpid() != PARSER:
                time.sleep(1.5)
            return page(source, number)
        PdfSource.page = slow_start
        doc, _, _, _ = parse(scanned(book(12), pages={{0}}), True, budget_s=4)
        print(json.dumps({{"status": doc.status, "pages": doc.stats and doc.stats.pages}}))
    """)
    assert result == {"status": "ok", "pages": 12}


def test_after_a_font_failure_in_one_copy_the_parser_reads_on_alone() -> None:
    # One parser stops recovering glyphs from the failure on; only the second copy met it.
    result = _run("""
        def failing(source, number):
            if source._font_inspection_failed:
                return page(source, 0)  # Stands for the text without recovered glyphs.
            source._font_inspection_failed = number == 4
            return page(source, number)
        PdfSource.page = failing
        compare(book(9))
    """)
    assert result["same"] and result["pages"] == 9


def test_copies_end_by_themselves_when_the_parser_is_killed() -> None:
    code = """
        def layout(number):
            print(os.getpid(), flush=True)
            while True: pass
        with side_by_side.side_by_side(range(6), layout, time.monotonic() + 1, 2) as ahead:
            time.sleep(30)
    """
    with subprocess.Popen(
        [sys.executable, "-c", _SETUP + textwrap.dedent(code)],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as parser:
        assert parser.stdout is not None
        children = [int(parser.stdout.readline()) for _ in range(2)]
        parser.kill()
        parser.wait()
        ends = time.monotonic() + 10
        while (alive := [c for c in children if _alive(c)]) and time.monotonic() < ends:
            time.sleep(0.05)
        for child in alive:
            os.kill(child, signal.SIGTERM)
        assert not alive


def _alive(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize(
    ("pages", "cores", "others", "expected"),
    [
        (400, 12, 0, 4),
        (400, 4, 0, 3),
        (400, 2, 0, 0),
        (39, 12, 0, 0),
        (400, 12, 2, 3),
        (400, 12, 9, 0),
    ],
)
def test_short_files_small_and_busy_machines_use_fewer_or_no_copies(
    monkeypatch: pytest.MonkeyPatch, pages: int, cores: int, others: int, expected: int
) -> None:
    monkeypatch.setattr(threading, "active_count", lambda: 1)
    monkeypatch.setattr(module, "_cores", lambda: cores)
    assert module.copies(pages, others) == expected


@pytest.mark.parametrize(
    ("quota", "expected"),
    [("max 100000", 3), ("200000 100000", 2), ("50000 100000", 0), (None, 3)],
)
def test_only_the_cores_this_process_may_use_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, quota: str | None, expected: int
) -> None:
    # A container or `taskset` can leave a few of the machine's cores.
    if quota:
        (tmp_path / "cpu.max").write_text(quota + "\n", encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "cpu_count", lambda: 64)
    monkeypatch.setattr(os, "sched_getaffinity", lambda _process: {0, 5, 9}, raising=False)
    monkeypatch.setattr(module, "_CPU_QUOTA", tmp_path / "cpu.max")
    assert module._cores() == expected


def test_a_parser_is_told_how_many_others_run(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = RawResource(
        "https://example.com/a.pdf", "https://example.com/a.pdf", 200, {}, b"", datetime.now(UTC)
    )
    told = []

    @contextmanager
    def spawn(directory: Path, *_: object, **__: object) -> Iterator[None]:
        told.append(json.loads((directory / "task.json").read_text(encoding="utf-8"))["others"])
        if len(told) == 1:
            reader.read_pdf(raw)
        raise RuntimeError("no parser in this test")
        yield

    monkeypatch.setattr(reader, "spawn", spawn)
    for _ in range(2):  # Both reads have ended when the third begins.
        with pytest.raises(RuntimeError):
            reader.read_pdf(raw)
    assert told == [0, 1, 0]


def test_a_process_with_threads_is_never_copied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(threading, "active_count", lambda: 2)
    assert module.copies(400, 0) == 0
