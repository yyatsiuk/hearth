"""The calibration report on an invented private folder: numbers only, nothing from the pages."""

import hashlib
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from evals.capability import calibrate_hard
from openpyxl import Workbook
from pypdf import PdfWriter

SECRET = "Invented-Confidential-Marker"
URLS = {
    "pdf": f"https://papers.example/{SECRET}.pdf",
    "xlsx": f"https://tables.example/{SECRET}.xlsx",
    "csv": f"https://tables.example/{SECRET}.csv",
}


def key(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


def write(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


def render(root: Path, folder: str, name: str, text: str, plain: str, code: Any = ()) -> None:
    snap = {"title": SECRET, "url": URLS["pdf"], "text": text, "plain": plain, "code": code}
    write(root / folder / f"{key(name)}.json", json.dumps(snap).encode())


def snippet(name: str) -> str:
    return f"def {name}(value):\n    return value * 2  # {name} doubles its input"


def private_folder(root: Path) -> None:
    deep, shallow, twice = snippet("deep"), snippet("shallow"), snippet("twice")
    long_text = shallow + "a" * 60_000 + deep + twice + "b" * 50_000 + twice + SECRET
    code = [["H", deep], ["H", shallow], ["H", twice], ["H", snippet("absent")], ["H", "x"]]
    render(root, "rendered", "long", long_text, "", code)
    render(root, "rendered", "short", f"{SECRET} short page", "")
    words = " ".join(f"w{i}" for i in range(300))
    render(root, "browser-ua-rendered", "js", words, "")
    render(root, "browser-ua-rendered", "plain", words, words)
    writer = PdfWriter()
    for _ in range(205):
        writer.add_blank_page(width=200, height=200)
    pdf = io.BytesIO()
    writer.write(pdf)
    write(root / "pdf" / key(URLS["pdf"]), pdf.getvalue())
    write(root / "pdf" / f"{key(URLS['pdf'])}.json", b'{"fetched_at": "2030-01-01T00:00:00"}')
    book = Workbook()
    book.active.title = SECRET[:20]
    book.create_sheet(f"{SECRET[:20]}-hidden").sheet_state = "hidden"
    book.create_sheet(f"{SECRET[:20]}-later")
    xlsx = io.BytesIO()
    book.save(xlsx)
    rows = "id,city\n" + "".join(f"r{i},{SECRET}\n" for i in range(5_200)) + "\n"
    for fmt, body in (("xlsx", xlsx.getvalue()), ("csv", rows.encode())):
        write(root / "http" / key(URLS[fmt]), body)
        write(root / "http" / f"{key(URLS[fmt])}.json", b'[200, {}, "2030-01-01T00:00:00"]')
    for n, (video, seconds) in enumerate(
        (("vid-a", 3_700), ("vid-b", 2400), ("vid-c", 3600), ("vid-c", 3600))
    ):
        reply = {"videoDetails": {"videoId": f"{SECRET}{video}", "lengthSeconds": str(seconds)}}
        write(root / "player" / f"reply{n}", json.dumps(reply).encode())
        write(root / "player" / f"reply{n}.json", b"[200, {}]")
    journal = [
        {"row": "B2", "pool": "arxiv", "url": URLS["pdf"], "decision": "rejected"},
        {"row": "B3", "pool": "xlsx", "source_url": URLS["xlsx"], "decision": "rejected"},
        {"row": "B3", "pool": "csv", "url": URLS["csv"], "decision": "kept"},
    ]
    write(root / "draw-journal.jsonl", "".join(json.dumps(e) + "\n" for e in journal).encode())


def test_calibration_reports_numbers_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    private_folder(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(sys, "argv", ["calibrate_hard", str(tmp_path)])
    calibrate_hard.main()
    out = capsys.readouterr().out
    report = json.loads(out)
    assert SECRET[:20] not in out and "example" not in out and "doubles" not in out
    assert not any(key(url) in out for url in URLS.values())
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    pages = report["rendered"]["rendered"]["characters"]
    assert pages["n"] == 2 and pages["at_least"]["20000"] == 1
    assert pages["at_least"]["200000"] == 0
    js = report["rendered"]["browser-ua-rendered"]
    assert js["plain_share"]["min"] == 0 and js["plain_share"]["max"] == 1
    assert js["very_hard_javascript"] == 1
    code = report["rendered"]["code_on_long_pages"]
    assert code["pages"] == code["pages_with_a_deep_block"] == 1
    assert (code["unmatched_blocks"], code["ambiguous_blocks"]) == (1, 1)
    assert code["single_match_offsets"]["n"] == 2
    assert code["single_match_offsets"]["at_least"]["10000"] == 1
    data = report["data_files"]
    assert data["xlsx_visible_sheets"]["max"] == 2
    assert data["xlsx_later_visible_sheets"]["max"] == 1
    assert data["csv_data_rows"]["max"] == 5_200 and data["csv_data_rows"]["at_least"]["5001"] == 1
    video = report["video"]
    assert video["seconds"]["n"] == 3 and video["very_hard_range"] == 1
    assert video["r8_added"] == 1
    if importlib.util.find_spec("pdfplumber") is None:
        assert report["pdf"] == {"unavailable": "pdfplumber is not installed"}
    else:
        arxiv = report["pdf"]["pages_by_family"]["arxiv"]
        assert arxiv["max"] == 205 and arxiv["at_least"]["100"] == 1


def test_distribution_uses_nearest_rank() -> None:
    result = calibrate_hard.distribution([float(v) for v in range(1, 11)], (5,))
    assert (result["p10"], result["p50"], result["p90"], result["max"]) == (1, 5, 9, 10)
    assert result["at_least"] == {"5": 6}
    assert calibrate_hard.distribution([]) == {"n": 0}


def test_csv_rows_count_bare_carriage_returns_and_skip_unreadable_files(tmp_path: Path) -> None:
    # Real CSVs ended lines with a bare \r, which csv.reader refuses unless the stream keeps
    # newlines untranslated; an oversized field stays unreadable and is counted, not raised.
    bodies = {
        "https://tables.example/carriage.csv": "id,city\r"
        + "".join(f"r{i},t{i}\r" for i in range(60)),
        "https://tables.example/plain.csv": "id,city\n"
        + "".join(f"r{i},t{i}\n" for i in range(70)),
        "https://tables.example/huge.csv": "id,note\n1," + "x" * 200_000 + "\n",
    }
    for url, body in bodies.items():
        write(tmp_path / "http" / key(url), body.encode())
        write(tmp_path / "http" / f"{key(url)}.json", b'[200, {}, "2030-01-01T00:00:00"]')
    families = {key(url): ("B3", "csv") for url in bodies}
    data = calibrate_hard.data_files(tmp_path, families)
    assert (data["csv_data_rows"]["n"], data["csv_data_rows"]["min"]) == (2, 60)
    assert data["csv_data_rows"]["max"] == 70
    assert (data["csv_unreadable"], data["xlsx_unreadable"]) == (1, 0)
