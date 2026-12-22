"""Queries reach the disk-backed reader through the installed tools and their renderers."""

import asyncio
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, SearchSettings, Settings
from hearth.daemon import app as daemon
from hearth.daemon import client
from hearth.engine.direct.client import DirectClient
from hearth.engine.router import Engine
from hearth.engine.table import read as table_read
from hearth.engine.table.scan import scan
from hearth.mcp import server as mcp_server
from hearth.models import PageRead, SearchOptions, SearchResponse, SearchResult
from hearth.reading.focus import Focus
from hearth.search.client import SearxngClient
from hearth.search.health import status as search_status
from hearth.tools.requests import Health
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_focused_table import _readings

_BASE = "http://127.0.0.1:8000/"
_CSV, _BOOK, _PAGE = (_BASE + name for name in ("items.csv", "items.xlsx", "notes.txt"))
_QUERY = "Which East Bay 2012 weekly_rate was recorded?"


@pytest.fixture
async def doors(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    files = {
        _CSV: (_readings("csv"), "text/csv"),
        _BOOK: (_readings("xlsx"), "application/octet-stream"),
        _PAGE: (b"The East Bay report is published each spring.", "text/plain"),
        **{_BASE + f"other{i}.txt": (b"A distant planet.", "text/plain") for i in range(4)},
    }

    def download(request: httpx.Request) -> httpx.Response:
        data, mime = files[str(request.url)]
        return httpx.Response(200, content=data, headers={"Content-Type": mime})

    def listings(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(
                200, json={"engines": [{"name": "local", "categories": ["general"]}]}
            )
        assert request.url.path == "/search" and request.url.params["engines"] == "local"
        return httpx.Response(200, json={"results": [{"title": "Records", "url": _BOOK}]})

    gate = SchemeGate()
    engine = Engine(
        settings, gate=gate, direct=DirectClient(gate, transport=httpx.MockTransport(download))
    )
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 512)
    monkeypatch.setattr(daemon, "create_engine", lambda *a, **kw: engine)
    monkeypatch.setattr(
        daemon,
        "SearxngClient",
        lambda settings, *, engine, **kw: SearxngClient(
            SearchSettings(min_interval_s=0),
            engine=engine,
            cache=kw["cache"],
            transport=httpx.MockTransport(listings),
        ),
    )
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
        yield


async def tool(name: str, **arguments: Any) -> str:
    reply = await mcp_server.server.call_tool(name, arguments)
    assert reply.content[0].type == "text"
    return reply.content[0].text


@pytest.mark.slow
async def test_mixed_batch_keeps_rows_and_ordinary_passages(doors: None) -> None:
    reply = await tool("batch_scrape", urls=[_CSV, _BOOK, _PAGE], query=_QUERY, max_chars_each=340)
    for item in reply.split("## ")[1:3]:
        assert "1 matched · 0 omitted" in item and "| East Bay | 2012 | 234.56 |" in item
        assert "123.45" not in item
    assert "Showing the whole document" in reply and "published each spring" in reply


@pytest.mark.slow
async def test_one_batch_query_selects_two_rows_in_one_workbook_scan(doors: None) -> None:
    with patch.object(table_read, "_worker", wraps=table_read._worker) as worker:
        reply = await tool("batch_scrape", urls=[_BOOK], query="East Bay 2011, 2012 weekly_rate")
    worker.assert_awaited_once()
    assert "Rows: 2 matched · 0 omitted." in reply
    assert "| East Bay | 2011 | 123.45 |" in reply
    assert "| East Bay | 2012 | 234.56 |" in reply


@pytest.mark.slow
@pytest.mark.parametrize("named", [True, False])
async def test_evidence_quotes_the_row_under_its_source(doors: None, named: bool) -> None:
    reply = await tool("evidence", question=_QUERY, **({"urls": [_PAGE, _BOOK]} if named else {}))
    assert _BOOK in reply and "1 matched · 0 omitted" in reply
    assert "| East Bay | 2012 | 234.56 |" in reply and "123.45" not in reply


@pytest.mark.slow
async def test_evidence_names_missing_selectors_for_its_source(doors: None) -> None:
    reply = await tool("evidence", urls=[_CSV], question="Explain the trends")
    assert _CSV in reply and "0 matched" in reply
    assert "row value" in reply and "column name" in reply and "network" not in reply


@pytest.mark.slow
async def test_search_attaches_the_table_lookup(doors: None) -> None:
    reply = await tool("search", query=_QUERY, scrape_top=1, max_chars_each=340)
    assert _BOOK in reply and "1 matched · 0 omitted" in reply
    assert "| East Bay | 2012 | 234.56 |" in reply


async def test_size_refusals_distinguish_whole_file_from_focused_cap(
    doors: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = await tool("batch_scrape", urls=[_CSV])
    assert "ERROR (size_limit)" in whole and "query" in whole
    monkeypatch.setattr("hearth.engine.table.read.TRANSFER_LIMIT", 512)
    focused = await tool("batch_scrape", urls=[_CSV], query=_QUERY)
    assert "ERROR (size_limit)" in focused and "smaller" in focused
    assert "Pass query" not in focused


async def test_partial_scan_receipt_survives_each_door(
    doors: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Expire the real scanner deterministically, including a query with no ranked passages.
    def expired(
        path: Path, focus: Focus, encoding: str, deadline: float, **_: object
    ) -> Awaitable[str]:
        return asyncio.to_thread(scan, path, focus.query, focus.limit, encoding, 0)

    monkeypatch.setattr("hearth.engine.table.read._worker", expired)
    for name, arguments in (
        ("batch_scrape", {"urls": [_CSV], "query": _QUERY}),
        ("evidence", {"urls": [_CSV], "question": _QUERY}),
        ("evidence", {"question": _QUERY}),
        ("search", {"query": _QUERY, "scrape_top": 1}),
    ):
        reply = await tool(name, **arguments)
        assert "Rows: 0 matched so far; the scan stopped at the time limit." in reply


@pytest.mark.slow
async def test_small_search_budget_keeps_whole_data_rows_and_an_honest_count(doors: None) -> None:
    reply = await tool("search", query="Other weekly_rate", scrape_top=1, max_chars_each=200)
    assert "220 matched" in reply and "| Other | 2011 | 2.34 |" in reply
    assert "208 omitted" not in reply and "Continue with offset" not in reply


async def test_explicit_full_batch_save_keeps_full_text_and_names_the_conflicting_option(
    doors: None, tmp_path: Path
) -> None:
    reply = await tool("save", urls=[_PAGE, _CSV], path=str(tmp_path / "saved"))
    assert "call scrape(url, query) with row values" in reply and "Pass query" not in reply
    assert "out_dir" not in reply and "save_to" not in reply
    assert any(
        "published each spring" in p.read_text(encoding="utf-8")
        for p in (tmp_path / "saved").glob("*.md")
    )


@pytest.mark.slow
async def test_evidence_spends_unused_space_on_the_matching_row(doors: None) -> None:
    urls = [_BOOK, *[_BASE + f"other{i}.txt" for i in range(4)]]
    reply = await tool("evidence", question=_QUERY, urls=urls, max_chars=1000)
    assert "| East Bay | 2012 | 234.56 |" in reply
    assert "5 pages read" in reply and len(reply) <= 1000


@pytest.mark.slow
async def test_deep_search_does_not_call_a_matching_workbook_unreadable(doors: None) -> None:
    reply = await tool("search", query=_QUERY, scrape_top=1, deep=True)
    assert "| East Bay | 2012 | 234.56 |" in reply
    assert "unreadable" not in reply and "size_limit" not in reply


@pytest.mark.slow
async def test_a_batch_bounds_concurrent_table_workers(
    doors: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = peak = 0

    async def worker(path: Path, focus: Focus, encoding: str, deadline: float, **_: object) -> str:
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            await asyncio.sleep(0.075)
            return scan(path, focus.query, focus.limit, encoding)
        finally:
            active -= 1

    monkeypatch.setattr("hearth.engine.table.read._worker", worker)
    text = await tool("batch_scrape", urls=[_CSV] * 6, query=_QUERY)
    assert text.count("| East Bay | 2012 | 234.56 |") == 6
    assert peak <= 2


@pytest.mark.slow
async def test_search_replaces_a_legacy_whole_file_failure(doors: None) -> None:
    legacy = SearchResult(
        title="Records", url=_BOOK, page=PageRead(status="error", reason="network")
    )
    await SQLiteCache().put_search(
        _QUERY,
        SearchOptions(deep=True, scrape_top=1),
        SearchResponse(query=_QUERY, results=(legacy,)),
        status_of=search_status,
    )
    reply = await tool("search", query=_QUERY, scrape_top=1, deep=True)
    assert "unreadable" not in reply and "| East Bay | 2012 | 234.56 |" in reply
