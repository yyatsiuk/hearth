"""A column named with a value binds it; every matched row can be reached; a save is whole."""

import asyncio
import csv
import io
import json
import re
import threading
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import Workbook

from hearth.config import PolicySettings, Settings
from hearth.daemon import app as daemon
from hearth.daemon import client
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.engine.table.scan import scan
from hearth.mcp import server as mcp_server
from hearth.output.render import copy_confined
from hearth.tools.requests import Health
from tests.support.engine_defaults import SchemeGate
from tests.unit.test_read_continuations import invoke, next_step

_HEADER = ["RTE", "CNTY", "POSTMILE", "DESCRIPTION", "TOT_TRK_AADT", "EST_YEAR"]
# The shape of Caltrans's truck counts: a route's own rows, and other routes' rows whose
# description names a junction with it.
_ROWS = [
    ["084", "QZ", "1.0", "ALDER FLAT, JCT. RTE. 205", "1940", "0"],
    ["092", "QZ", "2.0", "BIRCH HOLLOW, JCT. RTE. 205", "6120", "94"],
    ["205", "QZ", "3.0", "BIRCH HOLLOW, THIRD AVENUE", "9101", "1"],
    ["205", "QZ", "4.0", "CEDARTON, CEDAR AVENUE", "9102", "22"],
    ["205", "QY", "5.0", "ELMWOOD, ELM STREET", "8800", "1"],
    ["280", "QZ", "6.0", "FIRVIEW, JCT. RTE. 1", "3000", "1"],
    *[["082", "QZ", f"{n}.5", f"GLENTOWN, STREET {n}", f"{5000 + n}", "3"] for n in range(70)],
]


def _truck_csv(path: Path) -> Path:
    stream = io.StringIO()
    csv.writer(stream).writerows([_HEADER, *_ROWS])
    path.write_text(stream.getvalue(), encoding="utf-8")
    return path


def _values(text: str) -> set[str]:
    cells = re.sub(r" ?\| ?", "|", text)
    return {row[4] for row in _ROWS if f"|{row[4]}|" in cells}


def test_a_column_named_with_a_value_binds_the_value(tmp_path: Path) -> None:
    text = scan(_truck_csv(tmp_path / "truck.csv"), "RTE 205 CNTY QZ TOT_TRK_AADT", 2400)
    assert "Rows: 2 matched" in text and _values(text) == {"9101", "9102"}
    # A code asked without its leading zero.
    text = scan(_truck_csv(tmp_path / "truck.csv"), "RTE 84 CNTY QZ TOT_TRK_AADT", 2400)
    assert "Rows: 1 matched" in text and _values(text) == {"1940"}


def test_a_name_without_a_column_still_selects_its_row(tmp_path: Path) -> None:
    text = scan(_truck_csv(tmp_path / "truck.csv"), "CEDAR AVENUE TOT_TRK_AADT", 2400)
    assert "Rows: 1 matched" in text and _values(text) == {"9102"}


def test_a_column_followed_by_a_value_it_does_not_hold_reads_the_words_as_values(
    tmp_path: Path,
) -> None:
    path = _truck_csv(tmp_path / "truck.csv")
    # TOT_TRK_AADT is a measure: "QZ" after it is the county.
    text = scan(path, "TOT_TRK_AADT QZ", 20_000)
    assert "Rows: 75 matched" in text and {"1940", "9101", "3000"} <= _values(text)


def test_a_route_no_row_holds_is_not_read_as_the_county_beside_it(tmp_path: Path) -> None:
    path = _truck_csv(tmp_path / "truck.csv")
    # No row's RTE is 999. RTE 999 is a comparison, so the county's 75 rows do not answer it
    # (they were returned as the match, and a save wrote them): the reply says no row has it.
    text = scan(path, "RTE 999 CNTY QZ TOT_TRK_AADT", 20_000)
    assert "No row has RTE 999." in text and "No row has CNTY" not in text
    assert "Rows: 0 matched" in text and not _values(text)
    # The county alone is still its 75 rows.
    assert "Rows: 75 matched" in scan(path, "CNTY QZ TOT_TRK_AADT", 20_000)


def test_a_word_that_is_a_column_name_and_a_value(tmp_path: Path) -> None:
    path = tmp_path / "crops.csv"
    path.write_text(
        "Area,Item,Element,Year,Value\n"
        "India,Wheat,Production,2022,107742070\n"
        "India,Wheat,Area harvested,2022,31125000\n"
        "India,Rice,Area harvested,2022,47832000\n",
        encoding="utf-8",
    )
    text = scan(path, "India Wheat Area harvested 2022 Value", 2400)
    assert "Rows: 1 matched" in text and "| 31125000 |" in text and "107742070" not in text


def test_rows_shown_grow_with_the_limit_and_the_rest_are_reachable(tmp_path: Path) -> None:
    path = _truck_csv(tmp_path / "truck.csv")
    wide = scan(path, "QZ TOT_TRK_AADT", 20_000)
    assert "Rows: 75 matched · 0 omitted." in wide and len(_values(wide)) == 75
    short = scan(path, "QZ TOT_TRK_AADT", 2400)
    shown = len(_values(short))
    found = re.search(r"Next rows: offset=(\d+)", short)
    assert 12 < shown < 75 and found and "save_to" in short
    # The last matched row stands in last, so the next page starts after the rows before it.
    following = int(found[1])
    assert following == shown - 1 and "| 5069 |" in short
    rest = scan(path, "QZ TOT_TRK_AADT", 20_000, start=following)
    assert f"rows {following + 1}-75 shown" in rest
    assert _values(short) | _values(rest) == {row[4] for row in _ROWS if row[1] == "QZ"}


def _workbook(path: Path, sheets: dict[str, list[list[object]]]) -> Path:
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    book.save(path)
    return path


@pytest.fixture
async def daemon_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[dict[str, tuple[bytes, str]]]:
    """The real daemon's tools over files served by URL, with a small inline cap."""
    files: dict[str, tuple[bytes, str]] = {}
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))

    def download(request: httpx.Request) -> httpx.Response:
        data, mime = files[str(request.url)]
        return httpx.Response(200, content=data, headers={"Content-Type": mime})

    gate = SchemeGate()
    engine = Engine(
        settings, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(download))
    )
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 2048)
    monkeypatch.setattr(daemon, "create_engine", lambda *a, **kw: engine)
    app = daemon.create_app(settings, lambda: None)

    async def ready() -> Health:
        return Health(version="test", build_id="fixture", pid=1, policy_hash=settings.policy_hash)

    def connect(self: client.ServiceClient) -> None:
        self._http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        )

    monkeypatch.setattr(client, "ensure_running", ready)
    monkeypatch.setattr(client.ServiceClient, "__init__", connect)
    async with app.router.lifespan_context(app):
        yield files


async def _tool(*, save_to: str | None = None, **arguments: Any) -> str:
    """A scrape, or with `save_to` the `save` of the same read."""
    name, saving = ("save", {"path": save_to}) if save_to else ("scrape", {})
    reply = await mcp_server.server.call_tool(name, {"fallback": False, **saving, **arguments})
    assert reply.content[0].type == "text"
    return reply.content[0].text


@pytest.mark.parametrize(
    "outcome", [pytest.param("cancel", marks=pytest.mark.slow), "timeout", "non_ok"]
)
async def test_discarded_table_read_removes_its_completed_export(
    daemon_with: dict[str, tuple[bytes, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    url = "http://127.0.0.1:8000/items.csv"
    daemon_with[url] = (b"Item,Count\nApple,3\n", "text/csv")
    exported = asyncio.Event()
    paths: list[Path] = []

    async def interrupt(self: Engine, result: ScrapeResult, deadline: float) -> ScrapeResult:
        path = Path(result.document.meta["table_export"])
        assert "Apple,3" in await asyncio.to_thread(path.read_text)
        paths.append(path)
        exported.set()
        if outcome == "cancel":
            await asyncio.Future[None]()
        if outcome == "non_ok":
            return ScrapeResult(result.document.model_copy(update={"status": "error"}))
        raise TimeoutError("fixture deadline")

    monkeypatch.setattr(Engine, "_project", interrupt)
    target = tmp_path / "rows.csv"
    task = asyncio.create_task(_tool(url=url, save_to=str(target)))
    if outcome == "cancel":
        await asyncio.wait_for(exported.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert "ERROR" in await task
    assert len(paths) == 1
    assert not paths[0].exists()
    assert not target.exists()


async def test_cancelled_save_keeps_export_until_copy_thread_finishes(
    daemon_with: dict[str, tuple[bytes, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "http://127.0.0.1:8000/items.csv"
    daemon_with[url] = (b"Item,Count\nApple,3\n", "text/csv")
    loop = asyncio.get_running_loop()
    started: asyncio.Future[Path] = loop.create_future()
    finished = asyncio.Event()
    resume = threading.Event()

    def delayed_copy(target: Path, source: Path, roots: Sequence[Path], *, overwrite: bool) -> str:
        loop.call_soon_threadsafe(started.set_result, source)
        try:
            assert resume.wait(timeout=10)
            return copy_confined(target, source, roots, overwrite=overwrite)
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr("hearth.daemon.scrape_call.copy_confined", delayed_copy)
    target = tmp_path / "rows.csv"
    task = asyncio.create_task(_tool(url=url, save_to=str(target)))
    source = await asyncio.wait_for(started, timeout=10)
    expected = await asyncio.to_thread(source.read_bytes)
    try:
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(finished.wait(), timeout=10)
    assert await asyncio.to_thread(target.read_bytes) == expected
    assert not source.exists()


@pytest.mark.slow
async def test_a_save_with_a_query_writes_every_matched_row_as_csv(
    daemon_with: dict[str, tuple[bytes, str]], tmp_path: Path
) -> None:
    url = "http://127.0.0.1:8000/truck.csv"
    daemon_with[url] = (_truck_csv(tmp_path / "source.csv").read_bytes(), "text/csv")
    target = tmp_path / "rows.csv"
    text = await _tool(url=url, query="QZ TOT_TRK_AADT", save_to=str(target))
    assert "75 rows of 1 sheet" in text and "the query matched 75 rows" in text
    rows = list(csv.reader(target.read_text(encoding="utf-8").splitlines()))
    assert rows[0] == _HEADER and len(rows) == 76 and all(row[1] == "QZ" for row in rows[1:])
    # Paging the same query in the reply.
    page = await _tool(url=url, query="QZ TOT_TRK_AADT", max_chars=2400, offset=40)
    assert "Rows: 75 matched · rows 41-" in page
    # Rows fill a max_chars the caller sets; without one the reply stays compact.
    assert len(_values(await _tool(url=url, query="QZ TOT_TRK_AADT", max_chars=20_000))) == 75
    compact = await _tool(url=url, query="QZ TOT_TRK_AADT")
    assert len(_values(compact)) < 75 and "Next rows: scrape {" in compact


@pytest.mark.slow
async def test_a_save_says_what_the_inline_reply_says_of_a_condition_no_row_holds(
    daemon_with: dict[str, tuple[bytes, str]], tmp_path: Path
) -> None:
    url = "http://127.0.0.1:8000/cities.csv"
    daemon_with[url] = (b"City,Rank,State\nDenver,1,CO\nBoston,2,MA\n", "text/csv")
    for query, notice in (
        ("Rank is 50 State MA", "No row has Rank 50."),
        ("City is Denver State is MA", "No row satisfies both City Denver and State MA."),
    ):
        target = tmp_path / "rows.csv"
        inline = await _tool(url=url, query=query)
        text = await _tool(url=url, query=query, save_to=str(target))
        assert notice in inline and "Rows: 0 matched" in inline
        assert "0 rows of 0 sheets" in text and "the query matched 0 rows" in text
        assert notice in text and "PARTIAL" not in text
        assert target.read_text(encoding="utf-8") == ""
        target.unlink()


@pytest.mark.slow
async def test_a_save_of_a_workbook_writes_every_row_of_every_sheet(
    daemon_with: dict[str, tuple[bytes, str]], tmp_path: Path
) -> None:
    url = "http://127.0.0.1:8000/counts.xlsx"
    rows: list[list[object]] = [[f"Place {n}", n, n * 10] for n in range(450)]
    book = _workbook(
        tmp_path / "counts.xlsx",
        {"Preface": [], "Counts": [["place", "id", "count"], *rows], "Notes": [["note"], ["x"]]},
    )
    daemon_with[url] = (book.read_bytes(), "application/octet-stream")
    text = await _tool(url=url, save_to=str(tmp_path / "counts.md"))
    assert "451 rows of 2 sheets" in text and "PARTIAL" not in text
    saved = (tmp_path / "counts.md").read_text(encoding="utf-8")
    assert "## Sheet: Counts" in saved and "## Sheet: Notes" in saved
    assert "| Place 449 | 449 | 4490 |" in saved and saved.count("| Place ") == 450
    text = await _tool(url=url, save_to=str(tmp_path / "counts.csv"))
    lines = list(csv.reader((tmp_path / "counts.csv").read_text(encoding="utf-8").splitlines()))
    assert lines[0] == ["Sheet", "place", "id", "count"] and len(lines) == 453
    assert ["Counts", "Place 449", "449", "4490"] in lines and ["Notes", "x"] in lines


async def test_a_save_of_a_page_keeps_its_markdown(
    daemon_with: dict[str, tuple[bytes, str]], tmp_path: Path
) -> None:
    url = "http://127.0.0.1:8000/notes.txt"
    daemon_with[url] = (b"Counts are published each spring.", "text/plain")
    text = await _tool(url=url, save_to=str(tmp_path / "notes.md"))
    assert "characters)" in text and "rows of" not in text
    assert "published each spring" in (tmp_path / "notes.md").read_text(encoding="utf-8")


@pytest.mark.slow
@pytest.mark.parametrize("source", ["cli", "mcp"])
async def test_paging_uses_the_downloaded_type(
    daemon_with: dict[str, tuple[bytes, str]], source: str
) -> None:
    url = "http://127.0.0.1:8000/generator.txt"
    data = "station,group,rate\n" + "".join(f"S{i},blue,{i}\n" for i in range(40))
    daemon_with[url] = (data.encode(), "text/csv")
    first = await invoke(
        f"hearth scrape {url} --query 'blue rate' --max-chars 350 --no-fallback"
        if source == "cli"
        else "scrape "
        + json.dumps({"url": url, "query": "blue rate", "max_chars": 350, "fallback": False})
    )
    step = next_step(first, "Next rows")
    shown = re.findall(r"^\| ?S(\d+) ?\|", first.partition("Last matching row")[0], re.M)
    start = int(shown[-1]) + 1
    page = await invoke(step)
    # A person's table keeps its padding; an agent's does not.
    row = f"| S{start} | blue | {start} |" if source == "cli" else f"|S{start}|blue|{start}|"
    assert f"rows {start + 1}-" in page and row in page
    plain = url + "?view=plain"
    daemon_with[plain] = (b"The blue station opens soon.", "text/plain")
    text = await _tool(url=plain, query="blue", offset=1)
    assert "offset and query cannot" not in text and "blue station opens soon" in text


@pytest.mark.slow
async def test_workbook_discovered_in_a_download_can_page_query_and_save_all_rows(
    daemon_with: dict[str, tuple[bytes, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A document URL with no table suffix can deliver a workbook. Only the preview is clipped.
    url = "http://127.0.0.1:8000/download.txt"
    rows: list[list[object]] = [["place", "count"], *[[f"Town {n}", n] for n in range(230)]]
    book = _workbook(tmp_path / "input.xlsx", {"Counts": rows})
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 1024**2)
    daemon_with[url] = (book.read_bytes(), "application/octet-stream")
    first = await _tool(url=url)
    assert "Showing the first 200 rows" in first and "Town 229" not in first
    del daemon_with[url]  # Every subsequent view must use the same downloaded bytes.
    late = await _tool(url=url, query="Town 229 count")
    assert "Rows: 1 matched" in late and "|Town 229|229|" in late
    page = await _tool(url=url, query="count", offset=200, max_chars=3000)
    assert "rows 201-" in page and "|Town 200|200|" in page
    target = tmp_path / "all.csv"
    reply = await _tool(url=url, save_to=str(target))
    assert "230 rows of 1 sheet" in reply
    assert list(csv.reader(target.read_text(encoding="utf-8").splitlines())) == [
        [str(value) for value in row] for row in rows
    ]
