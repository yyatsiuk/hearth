import asyncio
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from mcp.types import CallToolResult

from hearth.answers.evidence.official import with_primary
from hearth.config import SearchSettings, Settings
from hearth.daemon import search_sources
from hearth.daemon.search_sources import SearchSources
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from hearth.policy.gate import PolicyGate
from hearth.search.client import SearxngClient
from hearth.tools.requests import SearchRequest
from tests.support.reply_service import installed_replies
from tests.unit.engine.test_pr_direct_security import Peer

_ISSUER = {"0": {"cik_str": 42, "ticker": "TCMP", "title": "Test Company Inc."}}
_FILING = "https://www.sec.gov/Archives/edgar/data/42/000000004226000002/report.htm"
_WRONG = "https://www.sec.gov/Archives/edgar/data/99/000000009926000001/press.htm"
_SUMMARY = "https://example-forum.com/results"
_QUERY = "Test Company fiscal 2026 10-K net income full year results"


async def _public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


async def test_search_mcp_lists_the_requested_primary_document(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def official(request: httpx.Request) -> httpx.Response:
        peer = {"network_stream": Peer("93.184.216.34")}
        if request.url == "https://www.sec.gov/files/company_tickers.json":
            return httpx.Response(200, json=_ISSUER, extensions=peer)
        assert request.url == "https://data.sec.gov/submissions/CIK0000000042.json"
        recent = {
            "form": ["10-K", "10-K", "8-K"],
            "accessionNumber": [
                "0000000042-27-000003",
                "0000000042-26-000002",
                "0000000042-26-000001",
            ],
            "reportDate": ["2027-01-01", "2026-09-30", "2026-11-02"],
            "filingDate": ["2027-02-05", "2026-11-02", "2026-11-02"],
            "primaryDocument": ["next.htm", "report.htm", "press.htm"],
        }
        return httpx.Response(
            200,
            json={"cik": "42", "name": "Test Company Inc.", "filings": {"recent": recent}},
            extensions=peer,
        )

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(
                200,
                json={
                    "engines": [
                        {"name": "fixture", "enabled": True, "categories": ["general"]},
                    ]
                },
            )
        assert request.url.params["q"] == _QUERY
        return httpx.Response(
            200,
            json={
                "results": [
                    {"engine": "fixture", "url": url, "title": title}
                    for url, title in [(_SUMMARY, "Summary"), (_WRONG, "Unrelated filing")]
                ]
            },
        )

    sources = SearchSources(
        PolicyGate(Settings(), resolver=_public_dns), transport=httpx.MockTransport(official)
    )
    search = SearxngClient(
        SearchSettings(min_interval_s=0),
        transport=httpx.MockTransport(backend),
        augment=sources,
        engine=_ReadingEngine(),
    )

    async def read(request: SearchRequest) -> SearchResponse:
        return await search.search(request.query, request.options)

    monkeypatch.chdir(tmp_path)
    installed_replies(monkeypatch, search=read)
    try:
        result = await mcp_server.server.call_tool(
            "search", {"query": _QUERY, "max_results": 2, "scrape_top": 1}
        )
    finally:
        await search.close()
        await sources.close()
    assert isinstance(result, CallToolResult) and not result.is_error
    reply = next(item.text for item in result.content if item.type == "text")
    assert "1. [Primary source] Test Company Inc. · Form 10-K" in reply
    assert _FILING in reply and _SUMMARY in reply and _WRONG not in reply
    assert "Read paper official" in reply and "Read paper summary" not in reply


@pytest.mark.parametrize(
    ("query", "status"),
    [("Test Company company profile", None), (_QUERY, 403), (_QUERY, 200)],
)
async def test_empty_failed_and_ineligible_lookups_leave_search_alone(
    query: str, status: int | None
) -> None:
    request_count = 0

    def official(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        assert status is not None
        return httpx.Response(status, json={}, extensions={"network_stream": Peer("93.184.216.34")})

    url = _SUMMARY if status is None else _WRONG
    original = SearchResponse(
        query=query, results=(SearchResult(url=url, title="Listing"),), cached=True
    )

    async def search() -> SearchResponse:
        return original

    sources = SearchSources(
        PolicyGate(Settings(), resolver=_public_dns), transport=httpx.MockTransport(official)
    )
    try:
        assert await sources(query, SearchOptions(), search()) is original
    finally:
        await sources.close()
    assert request_count == (0 if status is None else 1)


@pytest.mark.slow
async def test_slow_official_request_does_not_hold_search_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_sources, "_GRACE_S", 0.85)
    original = SearchResponse(query=_QUERY, results=(SearchResult(url=_SUMMARY, title="Summary"),))
    cancelled = asyncio.Event()
    unwound = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        try:
            await asyncio.Future()
        finally:
            cancelled.set()
            await asyncio.sleep(0.40)
            unwound.set()
        raise AssertionError("Unreachable")

    async def search() -> SearchResponse:
        return original

    sources = SearchSources(
        PolicyGate(Settings(), resolver=_public_dns), transport=httpx.MockTransport(slow)
    )
    started = asyncio.get_running_loop().time()
    try:
        assert await sources(_QUERY, SearchOptions(), search()) is original
        assert asyncio.get_running_loop().time() - started < 1.1
        await asyncio.wait_for(cancelled.wait(), 0.1)
        assert not unwound.is_set()
    finally:
        await sources.close()


@pytest.mark.parametrize(
    ("today", "listed"), [(date(2026, 11, 24), True), (date(2027, 3, 1), False)]
)
async def test_a_time_filter_admits_the_record_only_inside_its_window(
    today: date, listed: bool
) -> None:
    def official(request: httpx.Request) -> httpx.Response:
        peer = {"network_stream": Peer("93.184.216.34")}
        if request.url == "https://www.sec.gov/files/company_tickers.json":
            return httpx.Response(200, json=_ISSUER, extensions=peer)
        recent = {
            "form": ["10-K"],
            "accessionNumber": ["0000000042-26-000002"],
            "reportDate": ["2026-09-30"],
            "filingDate": ["2026-11-02"],
            "primaryDocument": ["report.htm"],
        }
        body = {"cik": "42", "name": "Test Company Inc.", "filings": {"recent": recent}}
        return httpx.Response(200, json=body, extensions=peer)

    original = SearchResponse(query=_QUERY, results=(SearchResult(url=_SUMMARY, title="Summary"),))

    async def search() -> SearchResponse:
        return original

    sources = SearchSources(
        PolicyGate(Settings(), resolver=_public_dns),
        transport=httpx.MockTransport(official),
        today=lambda: today,
    )
    try:
        response = await sources(_QUERY, SearchOptions(time_range="month"), search())
    finally:
        await sources.close()
    assert (response.results[0].url == _FILING) is listed
    assert response.results[-1].url == _SUMMARY


class _ReadingEngine:
    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        content = "Read paper official" if url == _FILING else "Read paper summary"
        return Document(
            url=url, final_url=url, status="ok", fetched_at=datetime.now(UTC), markdown=content
        )

    async def close(self) -> None:
        pass


def test_a_publisher_record_cannot_displace_the_only_complete_phrase_match() -> None:
    original = SearchResponse(
        query='"drive motor" recall',
        results=(SearchResult(url="https://example.org/recall", title="Drive motor recall"),),
    )
    for title, leads in (("Recall campaigns", False), ("Drive motor", True)):
        extra = SearchResult(url="https://agency.example/campaign", title=title)
        response = with_primary(original, SearchOptions(max_results=1), extra)
        assert response.results[0].url == (extra.url if leads else original.results[0].url)
