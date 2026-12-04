"""A focused table lookup scans past the inline limit and keeps source columns together."""

import asyncio
import io
import time
from pathlib import Path

import httpx
import pytest
from mcp.types import CallToolResult
from openpyxl import Workbook

from hearth.config import Settings, hearth_home
from hearth.engine.direct.client import BodyTooLarge, DirectClient, RawResource
from hearth.engine.ladder import outcomes
from hearth.engine.router import Engine
from hearth.engine.table.read import fetch_table
from hearth.engine.table.scan import scan
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions
from hearth.ports import Admission
from hearth.reading.focus import Focus, focused
from hearth.reading.request_budget import RequestBudget
from hearth.tools.requests import ScrapeRequest
from tests.support.engine_defaults import SchemeGate
from tests.support.reply_service import installed_replies
from tests.unit.engine.test_office import _deck


def _readings(extension: str) -> bytes:
    labels = ["place", "year", *[f"col_{i}" for i in range(36)], "weekly_rate"]
    rows = [
        labels,
        *[["Other", 2011, *([3] * 36), 2.34]] * 220,
        ["East Bay", 2011, *([3] * 36), 123.45],
        ["East Bay", 2012, *([3] * 36), 234.56],
    ]
    if extension == "csv":
        return "\n".join(",".join(map(str, row)) for row in rows).encode()
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    stream = io.BytesIO()
    workbook.save(stream)
    return stream.getvalue()


@pytest.mark.parametrize("extension", ["csv", "xlsx"])
@pytest.mark.parametrize("small", [False, True])
async def test_lookup_at_either_size(
    extension: str, small: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not small:
        monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 512)
    body = _readings(extension)
    engine = Engine(Settings(), gate=SchemeGate())
    url = "https://data.example/export." + extension
    await engine.direct.close()

    def response(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == url
        mime = "text/csv" if extension == "csv" else "application/octet-stream"
        return httpx.Response(200, content=body, headers={"Content-Type": mime})

    engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(response))
    try:

        async def scrape(body: ScrapeRequest) -> Document:
            return await engine.scrape(body.url, body.options)

        if small:
            # A cached full read has raw lines or a truncated worksheet, not a row lookup.
            full = await engine.scrape(url, ScrapeOptions(fallback=False))
            assert full.ok and "Other" in full.markdown
        installed_replies(monkeypatch, scrape=scrape)
        reply = await mcp_server.server.call_tool(
            "scrape",
            {"url": url, "query": "East Bay 2012 weekly_rate", "max_chars": 350, "fallback": False},
        )
        assert isinstance(reply, CallToolResult) and not reply.is_error
        text = "\n".join(item.text for item in reply.content if item.type == "text")
        assert "1 matched" in text and "0 omitted" in text
        assert "weekly_rate" in text and "234.56" in text
        assert "123.45" not in text and "Other" not in text
        second = await mcp_server.server.call_tool(
            "scrape",
            {"url": url, "query": "East Bay 2011 weekly_rate", "max_chars": 350, "fallback": False},
        )
        assert isinstance(second, CallToolResult) and not second.is_error
        next_text = "\n".join(item.text for item in second.content if item.type == "text")
        assert "123.45" in next_text and "234.56" not in next_text
    finally:
        await engine.close()


def test_count_includes_matching_rows_beyond_the_reply_budget(tmp_path: Path) -> None:
    path = tmp_path / "inventory.csv"
    path.write_text("label,year,units\n" + "Alpha,2020,99\n" * 25 + "Alpha,2019,13\n")
    text = scan(path, "Alpha 2020 units", 400)
    shown = text.count("| Alpha | 2020 | 99 |")
    assert 0 < shown < 25
    assert f"25 matched · {25 - shown} omitted" in text
    assert "| 13 |" not in text and len(text) <= 400


def test_no_matching_rows_keeps_the_requested_header(tmp_path: Path) -> None:
    path = tmp_path / "inventory.csv"
    path.write_text(
        ",".join(["district", *[f"item_{i}" for i in range(20)], "net_cost"])
        + "\n"
        + ",".join(["West", *(["6"] * 20), "12.19"])
        + "\n"
    )
    text = scan(path, "East net_cost", 240)
    assert "0 matched" in text and "net_cost" in text and "12.19" not in text


def test_long_series_identifies_the_first_and_last_matching_period(tmp_path: Path) -> None:
    path = tmp_path / "history.csv"
    path.write_text(
        "label,period,reading\n" + "".join(f"South,{n},{n + 10}.12\n" for n in range(2000, 2030))
    )
    text = scan(path, "South reading", 360)
    assert "period" in text and "| South | 2000 | 2010.12 |" in text
    assert "| South | 2029 | 2039.12 |" in text and "30 matched" in text
    assert len(text) <= 360


@pytest.mark.parametrize("status", [200, 429])
async def test_transfer_cap_and_refusal_remove_the_temporary_file(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    url = "https://data.example/export.csv"
    asked = []

    def response(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        return httpx.Response(status, headers={"content-type": "text/csv"}, content=b"a,b\n" * 100)

    monkeypatch.setattr("hearth.engine.table.read.TRANSFER_LIMIT", 100)
    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(response)) as client:
        if status == 200:
            with pytest.raises(BodyTooLarge, match="size cap"):
                await fetch_table(
                    client, url, Focus("a", 120), ScrapeOptions(timeout_s=3), time.monotonic() + 3
                )
        else:
            raw = await fetch_table(
                client, url, Focus("a", 120), ScrapeOptions(timeout_s=3), time.monotonic() + 3
            )
            assert isinstance(raw, RawResource) and raw.status == 429
    assert len(asked) == 1 and not list((hearth_home() / "run" / "tables").iterdir())


@pytest.mark.parametrize("explicit", [False, True])
async def test_scan_reserve_respects_the_callers_hard_deadline(
    monkeypatch: pytest.MonkeyPatch, explicit: bool
) -> None:
    async def response(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        return httpx.Response(200, content=b"label,value\nWest,19\n")

    async def scan_worker(path: Path, focus: Focus, encoding: str, deadline: float) -> str:
        async with asyncio.timeout_at(deadline):
            await asyncio.sleep(0.2)
        return "complete"

    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 12)
    monkeypatch.setattr("hearth.engine.table.read._worker", scan_worker)
    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(response)) as client:
        budget = RequestBudget(0.32, exclude_queue=False, ceiling_s=0.32 if explicit else 1)

        async def read() -> Document | None:
            async with budget:
                doc = await fetch_table(
                    client,
                    "https://data.example/items.csv",
                    Focus("West", 100),
                    ScrapeOptions(timeout_s=0.32),
                    budget.deadline,
                )
                assert isinstance(doc, Document)
                return doc

        if explicit:
            with pytest.raises(TimeoutError):
                await read()
        else:
            doc = await read()
            assert doc and doc.markdown == "complete"


def test_an_oversized_table_read_without_a_query_says_how_to_look_rows_up() -> None:
    cap = "Response exceeds size cap of 5242880 bytes"
    table = outcomes.error("https://data.example/rates.xlsx", cap)
    page = outcomes.error("https://data.example/report.html", cap)
    beyond = outcomes.error(
        "https://data.example/rates.csv", "Table exceeds size cap of 100663296 bytes"
    )
    assert table.block and "query" in table.block.suggestion
    assert page.block and "query" not in page.block.suggestion
    assert beyond.block and "query" not in beyond.block.suggestion


async def test_overlapping_questions_share_download_and_fresh_refetches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 30)
    calls = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return httpx.Response(200, content=b"label,period,amount\nFirst,2010,10\nSecond,2011,20\n")

    engine = Engine(Settings(), gate=SchemeGate())
    await engine.direct.close()
    engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(respond))

    async def read(query: str, fresh: bool = False) -> Document:
        with focused(query, 400):
            return await engine.scrape(
                "https://data.example/export.csv", ScrapeOptions(fresh=fresh, fallback=False)
            )

    try:
        a, b = await asyncio.gather(read("First amount"), read("Second amount"))
        assert a.ok and b.ok and "First" in a.markdown and "Second" in b.markdown
        assert calls == 1
        assert (await read("Second amount")).ok and calls == 1
        assert (await read("First amount", True)).ok and calls == 2
    finally:
        await engine.close()


async def test_small_file_without_focus_uses_the_ordinary_reader() -> None:
    body = b"site,price\nBirch,12\n"
    url = "https://data.example/small.csv"

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == url
        return httpx.Response(200, content=body, headers={"content-type": "text/csv"})

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(respond)) as client:
        raw = await fetch_table(client, url, None, ScrapeOptions(), time.monotonic() + 5)
    assert isinstance(raw, RawResource) and raw.body == body


async def test_fresh_table_replaces_both_ordinary_and_focused_views() -> None:
    url = "https://data.example/rates.csv"
    value = 13
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, text=f"site,rate\nElm,{value}\n", headers={"Content-Type": "text/csv"}
        )

    async with Engine(Settings(), gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(respond))
        with focused("Elm rate", 300):
            first = await engine.scrape(url)
            assert not first.cached and "| Elm | 13 |" in first.markdown
        value = 27
        assert "Elm,27" in (await engine.scrape(url, ScrapeOptions(fresh=True))).markdown
        with focused("Elm rate", 300):
            assert "| Elm | 27 |" in (await engine.scrape(url)).markdown
            value = 48
            assert "| Elm | 48 |" in (await engine.scrape(url, ScrapeOptions(fresh=True))).markdown
        assert "Elm,48" in (await engine.scrape(url)).markdown
    assert calls == 3


async def test_new_table_download_supersedes_cached_not_found() -> None:
    url = "https://data.example/later.csv"
    status = 404

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status, text="site,rate\nElm,27\n", headers={"Content-Type": "text/csv"}
        )

    async with Engine(Settings(), gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(respond))
        assert (await engine.scrape(url)).status == "not_found"
        status = 200
        with focused("Elm rate", 300):
            assert "| Elm | 27 |" in (await engine.scrape(url, ScrapeOptions(fresh=True))).markdown
        assert "Elm,27" in (await engine.scrape(url)).markdown


async def test_whole_and_focused_cache_hits_check_intermediate_redirects() -> None:
    url = "https://data.example/older.csv"
    hop = "https://example-forum.com/moved"
    final = "https://data.example/current.csv"

    class Gate(SchemeGate):
        deny_hop = False

        async def allows(self, url: str) -> Admission:
            if self.deny_hop and url == hop:
                return Admission(allowed=False, reason="redirect denied")
            return await super().allows(url)

    def respond(request: httpx.Request) -> httpx.Response:
        if str(request.url) == final:
            return httpx.Response(
                200, text="site,rate\nElm,27\n", headers={"Content-Type": "text/csv"}
            )
        return httpx.Response(302, headers={"Location": {url: hop, hop: final}[str(request.url)]})

    gate = Gate()
    async with Engine(Settings(), gate=gate) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(gate, transport=httpx.MockTransport(respond))
        assert (await engine.scrape(url)).ok
        gate.deny_hop = True
        for query in (None, "Elm rate"):
            with focused(query, 300):
                denied = await engine.scrape(url)
                assert not denied.ok and "Elm" not in denied.markdown


@pytest.mark.parametrize(
    "mime",
    [
        "application/octet-stream",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ],
)
async def test_non_workbook_at_a_table_url_keeps_its_reader_and_cache(mime: str) -> None:
    url = "https://data.example/export.xlsx"
    deck = _deck()
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=deck, headers={"Content-Type": mime})

    async with Engine(Settings(), gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(respond))
        for query in (None, None, "Quarterly plan"):
            with focused(query, 300):
                assert "## Slide 1: Quarterly plan" in (await engine.scrape(url)).markdown
    assert calls == 1


async def test_cache_rechecks_redirects_for_a_workbook_discovered_by_content() -> None:
    url = "https://data.example/download.txt"
    hop = "https://example-forum.com/download"
    final = "https://data.example/current.xlsx"
    data = _readings("xlsx")

    class Gate(SchemeGate):
        deny_hop = False

        async def allows(self, address: str) -> Admission:
            if self.deny_hop and address == hop:
                return Admission(allowed=False, reason="redirect denied")
            return await super().allows(address)

    def respond(request: httpx.Request) -> httpx.Response:
        if str(request.url) == final:
            return httpx.Response(200, content=data)
        return httpx.Response(302, headers={"Location": {url: hop, hop: final}[str(request.url)]})

    gate = Gate()
    async with Engine(Settings(), gate=gate) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(gate, transport=httpx.MockTransport(respond))
        assert (await engine.scrape(url)).ok
        gate.deny_hop = True
        with focused("East Bay weekly_rate", 350):
            denied = await engine.scrape(url)
        assert not denied.ok and denied.block and "redirect denied" in denied.block.evidence
        assert not denied.markdown
