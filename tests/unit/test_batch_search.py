import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

import hearth.search.backend as backend_module
import hearth.search.client as search_module
from hearth.config import SearchSettings
from hearth.mcp import server as mcp_server
from hearth.models import Document, SearchOptions, SearchResponse, SearchResult
from hearth.output.render import render_batch_search
from hearth.search.budget import bound_batch_response
from hearth.search.client import SearxngClient
from hearth.tools.requests import BatchSearchRequest
from tests.support.platform import ABSOLUTE_CWD
from tests.support.reply_service import installed_replies


async def test_mcp_batch_fails_when_backend_drops_connection_and_other_queries_time_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "BATCH_TIMEOUT_S", 0.1)
    calls = 0

    async def backend(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        assert request.url.path == "/config"
        calls += 1
        if calls > 1:
            await asyncio.Event().wait()
        raise httpx.RemoteProtocolError("backend closed before headers", request=request)

    client = SearxngClient(transport=httpx.MockTransport(backend))

    async def batch(body: BatchSearchRequest) -> tuple[SearchResponse, ...]:
        return await client.batch_search(body.queries, body.options)

    installed_replies(monkeypatch, batch_search=batch)
    try:
        with pytest.raises(ToolError, match="hearth setup") as error:
            await mcp_server.server.call_tool("batch_search", {"queries": ["one", "two"]})
        assert "Batch search timed out" in str(error.value)
    finally:
        await client.close()


async def test_shared_search_limit_spacing_and_cancellation_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    active = 0
    maximum = 0
    starts: list[float] = []
    release = asyncio.Event()
    two_started = asyncio.Event()
    third_started = asyncio.Event()
    now = 0.0
    yield_once = asyncio.sleep

    async def advance_clock(delay: float) -> None:
        nonlocal now
        # Like a real sleep, work that is already due (dispatched requests) runs first.
        await yield_once(0)
        now += delay

    # Exercise dispatch pacing deterministically; HTTP request construction can vary under load.
    monkeypatch.setattr(backend_module.asyncio, "sleep", advance_clock)

    async def backend(request: httpx.Request) -> httpx.Response:
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        starts.append(now)
        if len(starts) == 3:
            third_started.set()
        if active == 2:
            two_started.set()
        try:
            await release.wait()
            return httpx.Response(200, json={"results": [], "unresponsive_engines": []})
        finally:
            active -= 1

    client = SearxngClient(
        SearchSettings(min_interval_s=0.03),
        transport=httpx.MockTransport(backend),
        clock=lambda: now,
    )
    options = SearchOptions(engines="a")
    tasks = [asyncio.create_task(client.search(str(i), options)) for i in range(3)]
    try:
        await asyncio.wait_for(two_started.wait(), 10)
        assert maximum == 2
        assert starts[:2] == [0, 0]
        assert len(starts) == 2
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        await asyncio.wait_for(third_started.wait(), 10)
        assert starts[2] - starts[1] >= 0.03
        release.set()
        await asyncio.gather(*tasks[1:])
        assert maximum == 2
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.close()


async def test_batch_order_and_individual_backend_failure() -> None:
    async def backend(request: httpx.Request) -> httpx.Response:
        query = request.url.params["q"]
        if query == "slow":
            await asyncio.sleep(0.04)
        if query == "broken":
            raise httpx.ConnectError("failed", request=request)
        return httpx.Response(200, json={"results": [{"url": f"https://example.com/{query}"}]})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        results = await client.batch_search(("slow", "broken", "fast"), SearchOptions(engines="a"))
        assert [result.query for result in results] == ["slow", "broken", "fast"]
        assert results[0].results and results[2].results
        assert results[1].warnings and not results[1].results
    finally:
        await client.close()


async def test_engine_inventory_shares_backend_capacity_with_searches() -> None:
    started = 0
    maximum = 0
    active = 0
    two_started = asyncio.Event()
    release = asyncio.Event()

    async def backend(request: httpx.Request) -> httpx.Response:
        nonlocal started, maximum, active
        started += 1
        active += 1
        maximum = max(maximum, active)
        if started >= 2:
            two_started.set()
        try:
            await release.wait()
            return httpx.Response(200, json={"engines": [], "results": []})
        finally:
            active -= 1

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    options = SearchOptions(engines="a")
    tasks = [
        asyncio.create_task(client.search("a", options)),
        asyncio.create_task(client.search("b", options)),
        asyncio.create_task(client.enabled_engines()),
    ]
    try:
        await asyncio.wait_for(two_started.wait(), 10)
        await asyncio.sleep(0.01)
        assert maximum == 2
    finally:
        release.set()
        await asyncio.gather(*tasks)
        await client.close()


async def test_batch_deadline_keeps_completed_results_and_releases_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "BATCH_TIMEOUT_S", 0.05)

    async def backend(request: httpx.Request) -> httpx.Response:
        query = request.url.params["q"]
        if query == "slow":
            await asyncio.sleep(1)
        return httpx.Response(200, json={"results": [{"url": f"https://example.com/{query}"}]})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    options = SearchOptions(engines="a")
    try:
        responses = await client.batch_search(("done", "slow", "also-done"), options)
        assert responses[0].results and responses[2].results
        assert "timed out" in responses[1].warnings[0].lower()
        assert (await client.search("after", options)).results
    finally:
        await client.close()


def test_batch_query_validation_and_bounded_output() -> None:
    for queries in ((), ("ok", ""), ("x" * 4097,), ("x",) * 11):
        with pytest.raises(ValidationError):
            BatchSearchRequest(cwd=ABSOLUTE_CWD, queries=queries)
    responses = tuple(
        SearchResponse(
            query=f"q{i}", results=(SearchResult(title="x" * 50000, url="https://example.com"),)
        )
        for i in range(10)
    )
    output = render_batch_search(responses)
    assert len(output) <= 60_000
    assert all(f"Search: q{i}" in output for i in range(10))
    assert output.count("Engine health:") == 10
    # A single over-long field is cut where it stands, so this batch fits whole.
    assert output.count("… (truncated)") == 10 and "Left out" not in output
    # Many results still exceed the batch budget: every query and health line survives.
    many = tuple(
        SearchResponse(
            query=f"q{i}",
            results=tuple(
                SearchResult(title=f"t{j}", url=f"https://example.com/{j}", snippet="s" * 5000)
                for j in range(20)
            ),
        )
        for i in range(10)
    )
    output = render_batch_search(many)
    assert len(output) <= 18_000 and "Left out to fit: results " in output
    assert all(f"Search: q{i}" in output for i in range(10))
    assert output.count("Engine health:") == 10


def test_search_wire_budget_preserves_query_health_and_document_excerpt() -> None:
    long_url = "https://example.com/" + "a" * 3000
    doc = Document(
        url="https://example.com/doc",
        final_url="https://example.com/doc",
        status="ok",
        fetched_at=datetime.now(UTC),
        markdown="```python\n" + "x" * 1_400_000,
        tier="fallback",
        meta={"provider": "firecrawl", "credits_used": "1", "other": "omitted"},
    )
    response = SearchResponse(
        query="large",
        results=tuple(
            SearchResult(title="fixture", url=long_url + str(i), document=doc) for i in range(5)
        ),
        engines=({"name": "fixture", "ok": True},),
    )
    limited = bound_batch_response(response)
    assert len(limited.model_dump_json().encode()) < 1_000_000
    assert limited.query == "large" and limited.engines[0].ok
    assert len(limited.results) == 5 and limited.results[0].document is not None
    assert limited.results[0].url == long_url + "0"
    document = limited.results[0].document
    assert document.markdown.startswith("```python\n") and document.markdown.endswith("\n```")
    assert document.meta == {"provider": "firecrawl", "credits_used": "1"}
    assert "offset=" in " ".join(document.diagnostics.warnings)
    assert "truncated" in " ".join(limited.warnings).lower()


def test_bounded_batch_warns_when_it_omits_the_only_phrase_match() -> None:
    query = '"wind power"'
    hit = SearchResult(title="wind power", url="https://example.com/" + "a" * 1_000_000)
    limited = bound_batch_response(SearchResponse(query=query, results=(hit,)))
    assert not limited.results
    assert "No result contains the quoted phrase «wind power»." in limited.warnings
