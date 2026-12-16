"""The very hard tier through LiveSource, workbook sheets and HN frames, on invented inputs."""

import io
import json
import random
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from evals.capability import capture, capture_hard, qualify_extreme
from evals.capability.network import Network, Page, Reject, Rules
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate, Index
from openpyxl import Workbook

type Data = dict[str, Any]
VERY: Data = {"tier": "very hard"}
URL = "https://tables.example/book.xlsx"
VIDEO = "https://www.youtube.com/watch?v=invented"


def source(tmp_path: Path) -> LiveSource:
    return LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))


def info(seconds: int) -> Data:
    return {
        "duration": seconds,
        "title": "An invented lecture",
        "description": "",
        "chapters": [],
        "events": [(float(t), f"line {t}") for t in range(0, seconds, 5)],
    }


def test_tier_reaches_recipe_evidence_and_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    monkeypatch.setattr(live, "_captions", lambda url, fresh: info(3_700))
    url, evidence = live.capture(
        "B7", 31, Candidate(VIDEO, "video"), random.Random(4), tier="very hard"
    )
    assert evidence["tier"] == "very hard" and evidence["start_second"] >= 1_800
    assert live.pending["recipe"] == {"tier": "very hard", "second": evidence["start_second"]}
    live.kept({"id": "B7-31"})
    stored = json.loads((tmp_path / "recipes" / "B7-31.json").read_text(encoding="utf-8"))
    assert stored["recipe"]["tier"] == "very hard"
    # The recheck reads the frozen second although the video no longer meets the dial.
    shorter = info(3_600) | {"events": info(3_700)["events"]}
    monkeypatch.setattr(live, "_captions", lambda url, fresh: shorter)
    again = live.refresh({"id": "B7-31", "row": "B7", "url": url})
    assert again["start_second"] == evidence["start_second"] and "tier" not in again
    # A hard capture has no tier anywhere and keeps the hard duration range.
    monkeypatch.setattr(live, "_captions", lambda url, fresh: info(3_700))
    _, hard = live.capture("B7", 1, Candidate(VIDEO, "video"), random.Random(4))
    assert "tier" not in hard and live.pending["recipe"] == {"second": hard["start_second"]}


def test_pdf_pages_are_counted_before_text_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = source(tmp_path)
    file = tmp_path / "invented.pdf"
    file.write_bytes(b"%PDF-1.7 invented")
    monkeypatch.setattr(live.net, "pdf", lambda url, fresh: file)
    monkeypatch.setattr(capture_hard, "pdf_pages", lambda path: 99)
    read: list[Path] = []

    def text(path: Path, *, born_digital: bool) -> list[str]:
        read.append(path)
        return [f"Page body {n}" for n in range(150)]

    monkeypatch.setattr(capture, "pdf_text", text)
    with pytest.raises(Reject, match="too few PDF pages"):
        live._pdf("https://papers.example/a.pdf", 31, random.Random(1), dict(VERY), False)
    assert not read
    monkeypatch.setattr(capture_hard, "pdf_pages", lambda path: 150)
    recipe = dict(VERY)
    evidence = live._pdf("https://papers.example/a.pdf", 31, random.Random(1), recipe, False)
    assert read and recipe["page"] >= 51 and evidence["page"] == recipe["page"]
    # A hard PDF never counts pages first.
    monkeypatch.setattr(capture_hard, "pdf_pages", lambda path: pytest.fail("counted"))
    live._pdf("https://papers.example/a.pdf", 1, random.Random(1), {}, False)


def table(rows: int, tag: str) -> list[list[str]]:
    return [["code", "colour"], *([f"{tag}-{i}", f"{tag} shade {i % 7}"] for i in range(rows))]


def workbook(sheets: list[tuple[str, str, list[list[str]]]]) -> bytes:
    book = Workbook()
    book.remove(book.active)
    for name, state, cells in sheets:
        sheet = book.create_sheet(name)
        sheet.sheet_state = state
        for line in cells:
            sheet.append(line)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


SHEETS = [
    ("Cover", "visible", table(80, "cover")),
    ("Secret", "hidden", table(80, "secret")),
    ("Notes", "visible", [["only"], ["a note"]]),
    ("Stock", "visible", table(60, "stock")),
    ("Prices", "visible", table(70, "price")),
]


def test_workbook_states_follow_pandas_order() -> None:
    blob = workbook(SHEETS)
    assert capture_hard.sheets(blob) == [(name, state) for name, state, _ in SHEETS]
    assert capture_hard.later_sheets(blob) == ["Notes", "Stock", "Prices"]


def test_xlsx_fact_comes_from_a_later_visible_sheet() -> None:
    pytest.importorskip("pandas")
    blob = workbook(SHEETS)
    chosen = set()
    for seed in range(12):
        recipe = dict(VERY)
        evidence = qualify_extreme.data_file(blob, "xlsx", URL, random.Random(seed), recipe)
        sheet = recipe["sheet"]
        chosen.add(sheet)
        assert evidence["answer"].startswith({"Stock": "stock", "Prices": "price"}[sheet])
        assert f"on sheet {sheet!r}" in evidence["question"]
        assert evidence["locator"].startswith(f"sheet {sheet}; ")
    assert chosen == {"Stock", "Prices"}
    for sheets in (SHEETS[:3], SHEETS[:1]):
        with pytest.raises(Reject, match="no qualifying later sheet"):
            qualify_extreme.data_file(workbook(sheets), "xlsx", URL, random.Random(1), dict(VERY))
    # An empty later sheet is passed over, not taken as an unreadable workbook.
    blank = workbook([SHEETS[0], ("Blank", "visible", []), SHEETS[3]])
    recipe = dict(VERY)
    qualify_extreme.data_file(blank, "xlsx", URL, random.Random(1), recipe)
    assert recipe["sheet"] == "Stock"


def test_sheet_recheck_follows_its_name_after_a_reorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pandas")
    recipe = dict(VERY)
    first = qualify_extreme.data_file(workbook(SHEETS), "xlsx", URL, random.Random(2), recipe)
    chosen = next(sheet for sheet in SHEETS if sheet[0] == recipe["sheet"])
    reordered = workbook([chosen, *(sheet for sheet in SHEETS if sheet is not chosen)])
    live = source(tmp_path)
    monkeypatch.setattr(live.net, "get", lambda url, **kwargs: Page(url, 200, {}, reordered))
    again = live._table(Candidate(URL, "xlsx"), URL, random.Random(9), recipe, True)
    assert again["answer"] == first["answer"] and again["locator"] == first["locator"]
    with pytest.raises(Reject, match="sheet locator missing"):
        capture_hard.sheet_table(workbook(SHEETS[:2]), recipe["sheet"])
    # A hard recipe still reads the first sheet of the reordered workbook.
    hard = live._table(Candidate(URL, "xlsx"), URL, random.Random(9), {}, True)
    assert hard["answer"].startswith(recipe["sheet"].lower()[:5])
    assert "on sheet" not in hard["question"]


def csv_file(rows: int) -> bytes:
    lines = ["id,city"] + [f"r{i},town {i}" for i in range(rows)]
    return ("\n".join(lines) + "\n").encode()


def test_csv_row_is_drawn_beyond_the_skipped_rows() -> None:
    pytest.importorskip("pandas")
    with pytest.raises(Reject, match="too few data rows"):
        qualify_extreme.data_file(csv_file(5_000), "csv", URL, random.Random(1), dict(VERY))
    for seed in range(30):
        recipe = dict(VERY)
        qualify_extreme.data_file(csv_file(6_000), "csv", URL, random.Random(seed), recipe)
        assert int(recipe["value"].removeprefix("r").removeprefix("town ")) >= 5_000
    # The frozen key finds its row again by value, wherever it now sits.
    shuffled = csv_file(6_000).splitlines()
    head, body = shuffled[0], shuffled[1:]
    blob = b"\n".join([head, *reversed(body)])
    again = qualify_extreme.data_file(blob, "csv", URL, random.Random(5), recipe)
    assert again["locator"] == f"{recipe['key_column']}={recipe['value']}; {recipe['column']}"


@pytest.mark.parametrize(
    ("family", "days", "points"),
    [("video", 365, 200), ("video-730", 730, 200), ("video-long", 1_825, 100)],
)
def test_hn_video_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, family: str, days: int, points: int
) -> None:
    instant = datetime.fromisoformat("2030-01-01T12:00:00+00:00")
    index = Index(Network(tmp_path, Rules((), frozenset())), instant)
    filters = []

    def query(url: str, **params: Any) -> Data:
        filters.append(params["numericFilters"])
        return {"nbHits": 1, "hits": [{"url": "https://youtu.be/invented"}]}

    monkeypatch.setattr(index, "api", query)
    assert [c.kind for c in index.stream(family, random.Random(1))] == ["video"]
    end = int(instant.timestamp())
    assert filters == [f"points>={points},created_at_i>={end - days * 86_400},created_at_i<{end}"]


def test_an_empty_cell_on_a_later_sheet_is_judged_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An open.canada.ca workbook's later sheet came back from pandas with two float NaN cells
    # despite dtype=str; unique_columns then called .strip() on one and stopped the draw
    # instead of judging the file (2026-12-13).
    pd = pytest.importorskip("pandas")
    cells = [["key", "value"]] + [[f"k{i}", float("nan") if i == 3 else f"v{i}"] for i in range(60)]
    frame = pd.DataFrame(cells, dtype=object)
    monkeypatch.setattr(pd, "read_excel", lambda *_a, **_k: {"data": frame})
    blob = workbook([("cover", "visible", [["a", "b"], ["1", "2"]]), ("data", "visible", [])])
    headers, rows = capture_hard.sheet_tables(blob, ["data"])["data"]
    assert all(isinstance(cell, str) for row in rows for cell in row)
    assert rows[3] == ["k3", ""]
    assert qualify_extreme.qualify.unique_columns(headers, rows) == [0]
