"""Helpers recognise the pages of a long scan; the document stays what one parser reads."""

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from hearth.engine.pdf import hands
from hearth.reading.pdf_named import request

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no recognition here")

# Parser and helpers are processes of their own, as in a real read. Both load this file: it
# replaces the engine by one that answers a page's number, slowly enough for helpers to matter.
_ENGINE = """
import json, os, subprocess, sys, time
from datetime import UTC, datetime
from pathlib import Path
from hearth.engine.pdf import hands, ocr, reader
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.engine.pdf.source import PdfSource, Raster
from hearth.raw_resource import RawResource
from tests.support.pdf_builder import PdfBuilder
from tests.support.scanned_pdf import scanned

HOME, FAULT = Path(os.environ["HEARTH_HOME"]), os.environ.get("TEST_FAULT", "")
HELPER = os.environ.get("TEST_HELPER") == "1"
PAGE_S = 0.025
number_of = [None]
real_raster = PdfSource.raster

def raster(source, number, dpi):
    number_of[0] = number
    if FAULT == f"page {number}":
        raise ValueError("this page cannot be drawn")
    return Raster(b"", 612, 792, 612, 1.0)

def await_helpers():
    # A busy machine starts a helper late: the parser must not have read the file by then.
    marker = "initializing" if FAULT == "never ready" else "ready"
    until = time.monotonic() + 20
    while time.monotonic() < until:
        rows = [row[0] for row in log(keep=True)]
        if rows.count(marker) >= rows.count("start"):
            return
        time.sleep(0.1)

def recognise(raster, timeout_s, *, strict=False):
    number = number_of[0]
    if number is None:
        marker = "initializing" if FAULT == "never ready" else "ready"
        with open(HOME / "log", "a") as log:
            print(marker, 0, 0, 0, file=log)
        if FAULT == "never ready":
            time.sleep(60)
        return () if FAULT == "no engine" else (OcrLine("ready", (0, 0, 1, 1), 1),)
    if not HELPER:
        await_helpers()
    with open(HOME / "log", "a") as log:
        log.write(f"{'helper' if HELPER else 'parser'} {os.getpid()} {number} "
                  f"{os.environ.get('OMP_THREAD_LIMIT', 'all')}\\n")
    if HELPER and FAULT == "refuses":  # Its Tesseract is killed or cannot start.
        if strict:
            raise ocr.OcrFailed("CalledProcessError")
        return ()
    if FAULT == "blank" and number % 2:
        return ()
    if HELPER and FAULT == "dies":
        os._exit(3)
    if HELPER and FAULT == "program" and number >= 8:
        program = subprocess.Popen(["sleep", "60"])
        with open(HOME / "log", "a") as log:
            log.write(f"program {program.pid} {number} 0\\n")
        program.wait()
    if HELPER and FAULT == "hangs":
        time.sleep(60)
    # Only concurrent reads need time for the other processes to take pages.
    if HELPER or hands.HANDS:
        if timeout_s < PAGE_S:
            return None
        time.sleep(PAGE_S)
    text = f"Ledger page {number + 1} lists {number * 37} barrels"
    return (OcrLine(text, (50.0, 60.0 + number, 400.0, 72.0 + number), 0.5 + number / 1000),)

PdfSource.raster, ocr.recognise, ocr.unavailable = raster, recognise, lambda: None
hands.sample_raster = lambda *_: None
ocr.start_warm_up = lambda: None
helper_command = [sys.executable, "-P", "-c", "import sys; exec(open(sys.argv[1]).read()); "
                  "hands.main(Path(sys.argv[2]), float(sys.argv[3]))", os.environ["TEST_ENGINE"]]

def command(source, stop):
    with open(HOME / "log", "a") as log:
        log.write("start 0 0 0\\n")
    os.environ["TEST_HELPER"] = "1"
    return [*helper_command, str(source), str(stop)]

hands.command = command

def book(pages, text=()):
    pdf = PdfBuilder()
    for n in range(pages):
        pdf.page().text(56, 60, f"Printed page {n + 1} has text of its own", size=11)
    return scanned(pdf.build(), pages=[n for n in range(pages) if n not in text], dpi=20)

def parse(body, count, budget_s=30, **how):
    hands.HANDS, hands.share = count, lambda others: 9
    raw = RawResource("https://example.org/a.pdf", "https://example.org/a.pdf", 200,
                      {"content-type": "application/pdf"}, body, datetime(2026, 1, 1, tzinfo=UTC))
    raw.save(HOME / "input")
    return reader._parse_pdf(raw, budget_s=budget_s, saved=HOME / "input", **how)

def log(keep=False):
    path = HOME / "log"
    rows = [line.split() for line in path.read_text().splitlines()] if path.exists() else []
    if not keep:
        path.unlink(missing_ok=True)
    return rows

def compare(body, budget_s=30, **how):
    alone = parse(body, 0, budget_s, **how)
    log()
    started = time.monotonic()
    helped = parse(body, 2, budget_s, **how)
    seconds = time.monotonic() - started
    rows = log()
    print(json.dumps({
        "same": alone == helped, "status": helped.status, "pages": helped.stats.pages,
        "warnings": helped.diagnostics.warnings, "seconds": seconds,
        "helper": sorted(int(n) for who, _, n, _ in rows if who == "helper"),
        "started": sum(who == "start" for who, *_ in rows),
        "initializing": sum(who == "initializing" for who, *_ in rows),
        "threads": {who: sorted({t for w, _, _, t in rows if w == who})
                    for who in ("helper", "parser")},
        "threads after": os.environ.get("OMP_THREAD_LIMIT"),
        "parser": [int(n) for who, _, n, _ in rows if who == "parser"],
        "processes": sorted({int(pid) for who, pid, _, _ in rows if who == "helper"}),
    }))
"""


def _command(folder: Path, case: str, fault: str) -> tuple[list[str], dict[str, str]]:
    engine = folder / "engine.py"
    engine.write_text(_ENGINE, encoding="utf-8")
    home = folder / "home"
    home.mkdir(mode=0o700)
    root = str(Path(__file__).parents[3])
    env = {
        **os.environ,
        "HEARTH_HOME": str(home),
        "TEST_ENGINE": str(engine),
        "TEST_FAULT": fault,
        "PYTHONPATH": root,
    }
    env.pop("OMP_THREAD_LIMIT", None)
    return [sys.executable, "-c", _ENGINE + textwrap.dedent(case)], env


def _run(folder: Path, case: str, fault: str = "") -> dict[str, object]:
    command, env = _command(folder, case, fault)
    done = subprocess.run(
        command, env=env, capture_output=True, encoding="utf-8", timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, object] = json.loads(done.stdout.splitlines()[-1])
    return result


def _alive(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    return True


def _pages(result: dict[str, object], who: str) -> list[int]:
    pages = result[who]
    assert isinstance(pages, list)
    return pages


def test_helpers_take_pages_and_the_document_is_the_same(tmp_path: Path) -> None:
    result = _run(tmp_path, "compare(book(60), searching=True)")

    assert result["same"]
    assert result["pages"] == 60
    assert len(_pages(result, "helper")) > 20
    assert sorted([*_pages(result, "helper"), *_pages(result, "parser")]) == list(range(60))
    assert result["threads"] == {"helper": ["1"], "parser": ["1", "all"]}
    assert result["threads after"] is None
    processes = _pages(result, "processes")
    assert processes and not any(map(_alive, processes))


def test_single_scans_in_a_long_text_file_start_no_helper(tmp_path: Path) -> None:
    # Copies of the parser lay out the text pages between them.
    case = """
    scans = (40, 90, 120, 150, 170)
    compare(book(200, text=set(range(200)) - set(scans)), searching=True, spread=True)
    """
    result = _run(tmp_path, case)

    assert result["same"]
    assert result["parser"] == [40, 90, 120, 150, 170]
    assert result["started"] == 0


def test_a_short_scan_starts_no_helper(tmp_path: Path) -> None:
    result = _run(tmp_path, "compare(book(11), searching=True)")

    assert result["same"]
    assert result["started"] == 0


def test_text_pages_between_scans_keep_their_own_text(tmp_path: Path) -> None:
    result = _run(tmp_path, "compare(book(40, text=(9, 10, 20, 31, 39)), searching=True)")

    assert result["same"]
    assert not {9, 10, 20, 31, 39} & set(_pages(result, "helper"))


def test_a_reply_that_ends_when_it_is_full_starts_no_helper(tmp_path: Path) -> None:
    result = _run(tmp_path, "compare(book(30), shown=100)")

    assert result["started"] == 0


@pytest.mark.parametrize("fault", ["dies", "refuses", "never ready", "no engine"])
def test_the_parser_reads_what_a_lost_helper_had(tmp_path: Path, fault: str) -> None:
    result = _run(tmp_path, "compare(book(40), searching=True)", fault)

    assert result["same"]
    assert result["pages"] == 40
    assert result["started"] == 2
    if fault == "never ready":
        assert result["initializing"] == 2
    assert bool(_pages(result, "helper")) == (fault in {"dies", "refuses"})


def test_a_blank_page_a_helper_read_is_not_read_again(tmp_path: Path) -> None:
    result = _run(tmp_path, "compare(book(60), searching=True)", "blank")

    assert result["same"]
    assert any(page % 2 for page in _pages(result, "helper"))
    assert sorted([*_pages(result, "helper"), *_pages(result, "parser")]) == list(range(60))


def test_a_page_that_cannot_be_drawn_fails_as_it_does_without_helpers(tmp_path: Path) -> None:
    case = """
    def failure(count):
        try:
            parse(book(30), count, searching=True)
        except ValueError as exc:
            return str(exc)
    print(json.dumps({"alone": failure(0), "helped": failure(2)}))
    """
    result = _run(tmp_path, case, "page 20")

    assert result["helped"] == result["alone"] == "this page cannot be drawn"


def test_a_helper_that_hangs_ends_the_read_in_time_with_the_pages_before_it(
    tmp_path: Path,
) -> None:
    # The helper hangs on its first page, whichever that is: a busy machine starts it late.
    case = "PAGE_S = 0.2\ncompare(book(40), 12, searching=True)"
    result = _run(tmp_path, case, "hangs")

    seconds = result["seconds"]
    assert isinstance(seconds, float)
    assert seconds < 13
    assert _pages(result, "helper")
    assert result["pages"] == _pages(result, "helper")[0]
    assert "pdf_time_limit" in str(result["warnings"])


def test_helpers_end_when_the_parser_is_killed(tmp_path: Path) -> None:
    command, env = _command(tmp_path, "PAGE_S = 0.3\nparse(book(200), 2, 60, searching=True)", "")
    parser = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL)
    log = tmp_path / "home" / "log"
    helpers: set[int] = set()
    until = time.monotonic() + 40
    while len(helpers) < 2 and time.monotonic() < until:
        time.sleep(0.05)
        rows = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        helpers = {int(row.split()[1]) for row in rows if row.startswith("helper")}
    parser.send_signal(signal.SIGKILL)
    parser.wait()
    until = time.monotonic() + 5
    while any(map(_alive, helpers)) and time.monotonic() < until:
        time.sleep(0.05)

    assert len(helpers) == 2
    assert not any(map(_alive, helpers))


@pytest.mark.parametrize("killed", [False, True])
def test_a_program_a_helper_runs_ends_with_the_read(tmp_path: Path, killed: bool) -> None:
    # Tesseract is a program of its own: ending only the helper would leave it at work.
    case = f"PAGE_S = 0.1\nparse(book(60), 2, {60 if killed else 12}, searching=True)"
    command, env = _command(tmp_path, case, "program")
    parser = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL)
    log = tmp_path / "home" / "log"
    programs: set[int] = set()
    until = time.monotonic() + 40
    while not programs and time.monotonic() < until:
        time.sleep(0.05)
        rows = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        programs = {int(row.split()[1]) for row in rows if row.startswith("program")}
    if killed:
        parser.send_signal(signal.SIGKILL)
    parser.wait()
    until = time.monotonic() + 5
    while any(map(_alive, programs)) and time.monotonic() < until:
        time.sleep(0.05)

    assert programs
    assert not any(map(_alive, programs))


def test_pages_helpers_recognised_are_kept_for_the_next_read(tmp_path: Path) -> None:
    case = """
    body = book(40)
    first = parse(body, 2, searching=True, keep=True)
    log()
    second = parse(body, 2, searching=True, keep=True)
    print(json.dumps({"same": first == second, "again": log()}))
    """
    result = _run(tmp_path, case)

    assert result == {"same": True, "again": []}


def test_a_named_page_starts_no_helper_until_the_read_goes_on(tmp_path: Path) -> None:
    case = """
    from hearth.reading.pdf_named import Request
    compare(book(40), searching=True, named=Request(**WANTED))
    """
    wanted = request("what does page 20 list", 1)
    assert wanted is not None
    result = _run(tmp_path, f"WANTED = {asdict(wanted)!r}\n" + textwrap.dedent(case))

    assert result["same"]
    assert result["started"] == 0


@pytest.mark.parametrize(("left", "cores", "count"), [(7, 9, 0), (8, 9, 2), (90, 1, 1), (90, 0, 0)])
def test_the_number_of_helpers_follows_pages_and_cores(
    monkeypatch: pytest.MonkeyPatch, left: int, cores: int, count: int
) -> None:
    monkeypatch.setattr(hands, "share", lambda others: cores)

    assert hands.helpers(left, 0) == count


@pytest.mark.parametrize(
    ("machine", "own", "files", "count"),
    [
        (16e9, "", {}, 2),
        (2e9, "", {}, 0),
        (16e9, "0::/", {"memory.max": "max"}, 2),
        (16e9, "0::/", {"memory.max": "2147483648"}, 0),
        # A service's own limit, one on the slice above it, and a path only the host knows.
        (16e9, "0::/system.slice/a.service", {"system.slice/a.service/memory.max": "1e9"}, 0),
        (16e9, "0::/system.slice/a.service", {"system.slice/memory.max": "1e9"}, 0),
        (16e9, "0::/docker/ab", {"memory.max": "1e9"}, 0),
        (16e9, "0::/b.service", {"a.service/memory.max": "1e9"}, 2),
        # Version 1, whose "no limit" is a huge number.
        (16e9, "4:memory:/", {"memory/memory.limit_in_bytes": "1e9"}, 0),
        (16e9, "4:cpu,memory:/a/b", {"memory/a/b/memory.limit_in_bytes": "1e9"}, 0),
        (16e9, "4:memory:/", {"memory/memory.limit_in_bytes": "9223372036854771712"}, 2),
    ],
)
def test_little_memory_starts_no_helper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: float,
    own: str,
    files: dict[str, str],
    count: int,
) -> None:
    for name, limit in files.items():
        file = tmp_path / "cgroup" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(limit.replace("1e9", "1000000000") + "\n", encoding="utf-8")
    (tmp_path / "own").write_text(f"7:cpuset:/x\n{own}\n" if own else "", encoding="utf-8")
    monkeypatch.setattr(hands, "_CGROUPS", tmp_path / "cgroup", raising=False)
    monkeypatch.setattr(hands, "_OWN_CGROUP", tmp_path / "own", raising=False)
    monkeypatch.setattr(hands, "share", lambda others: 9)
    monkeypatch.setattr(os, "sysconf", {"SC_PAGE_SIZE": 1, "SC_PHYS_PAGES": int(machine)}.get)

    assert hands.helpers(90, 0) == count
