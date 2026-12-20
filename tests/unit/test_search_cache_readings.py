"""A cached engine listing may be reused while a page read has its own policy and lifetime."""

import json
import sqlite3
from contextlib import AsyncExitStack, closing
from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import Settings, hearth_home
from hearth.daemon.documents import AdmittedEngine
from hearth.egress.context import route_scope
from hearth.models import PageRead, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from hearth.policy.gate import PolicyGate
from hearth.search.client import SearxngClient
from hearth.search.health import status as search_status
from tests.support.fake_engine import page
from tests.unit.test_fallback_policy import public_dns
from tests.unit.test_fallback_router import Provider, Reader

QUERY = "sample guide"
URL = "https://example-forum.com/article"


def listing() -> SearchResponse:
    return SearchResponse(query=QUERY, results=(SearchResult(url=URL, title=QUERY),))


@pytest.mark.parametrize(
    ("tier", "status"), [("connected_browser", "ok"), ("browser", "error"), ("adapter", "ok")]
)
async def test_attachment_is_absent_on_disk(tmp_path: Path, tier: str, status: str) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    marker = "synthetic attachment body"
    options = SearchOptions(scrape_top=1)
    doc = page(URL, text=marker).model_copy(
        update={"tier": tier, "status": status, "meta": {"official_weather": "alerts"}}
    )
    item = listing().results[0].model_copy(update={"document": doc})
    response = SearchResponse(query=QUERY, results=(item,))
    await cache.put_search(QUERY, options, response, status_of=search_status)
    with closing(sqlite3.connect(cache.path)) as conn:
        (payload,) = conn.execute("SELECT payload FROM searches").fetchone()
    assert marker not in payload
    hit = await cache.get_search(QUERY, options)
    assert hit and hit.results[0].document is None and response.results[0].document is doc
    await cache.close()


async def test_page_derived_excerpt_or_date_is_absent_on_disk(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    marker = "synthetic page excerpt"
    read = SearchResult(url=URL, title=QUERY, snippet=marker, page=PageRead(status="ok"))
    for opts, item in (
        (SearchOptions(deep=True), read),
        (SearchOptions(time_range="week"), SearchResult(url=URL, title=QUERY, snippet=marker)),
    ):
        await cache.put_search(
            QUERY, opts, SearchResponse(query=QUERY, results=(item,)), status_of=search_status
        )
        assert await cache.get_search(QUERY, opts) is None
    with closing(sqlite3.connect(cache.path)) as conn:
        payloads = conn.execute("SELECT payload FROM searches").fetchall()
    assert all(marker not in text for (text,) in payloads)
    await cache.close()


async def test_search_cache_separates_route_partitions(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    options = SearchOptions(max_results=1)
    with route_scope("direct", "fixture-a"):
        await cache.put_search(QUERY, options, listing(), status_of=search_status)
        assert await cache.get_search(QUERY, options)
    with route_scope("direct", "fixture-b"):
        assert await cache.get_search(QUERY, options) is None
    assert await cache.get_search(QUERY, options) is None
    await cache.close()


async def test_search_hit_rechecks_fallback_and_host_admission(tmp_path: Path) -> None:
    opts = SearchOptions(scrape_top=1, max_results=1, engines="one")
    config = hearth_home() / "config.toml"
    config.write_text("[fallback.firecrawl]\nenabled=true\n", encoding="utf-8")
    asked: list[str] = []

    def backend(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["q"])
        return httpx.Response(200, json={"results": [{"url": URL, "title": QUERY}]})

    settings, provider = Settings(), Provider()
    gate = PolicyGate(settings, resolver=public_dns)
    cache = SQLiteCache(tmp_path / "cache.db")
    async with (
        Reader(settings, gate=gate, fallback=provider, cache=cache) as reader,
        AsyncExitStack() as stack,
    ):
        client = SearxngClient(
            engine=AdmittedEngine(reader, gate),
            gate=gate,
            cache=cache,
            transport=httpx.MockTransport(backend),
        )
        stack.push_async_callback(cache.close)
        stack.push_async_callback(client.close)
        first = await client.search(QUERY, opts)
        assert first.results[0].document and first.results[0].document.tier == "fallback"
        # Rows written by older daemons could contain the complete paid attachment.
        with closing(sqlite3.connect(cache.path)) as conn, conn:
            conn.execute("UPDATE searches SET payload=?", (json.dumps(first.with_engine_ranks()),))
        config.write_text("[fallback.firecrawl]\nenabled=false\n", encoding="utf-8")
        second = await client.search(QUERY, opts)
        assert (
            second.cached
            and second.results[0].document
            and second.results[0].document.status == "blocked"
        )
        config.write_text('[[policy]]\nhost="example-forum.com"\ndeny=true\n', encoding="utf-8")
        third = await client.search(QUERY, opts)
        assert (
            third.cached
            and third.results[0].document
            and third.results[0].document.status == "error"
        )
        assert asked == [QUERY] and provider.calls == 1


async def test_failed_batch_item_has_error_status() -> None:
    async def broken(_: httpx.Request) -> httpx.Response:
        raise RuntimeError("private fixture detail")

    client = SearxngClient(transport=httpx.MockTransport(broken))
    try:
        (result,) = await client.batch_search((QUERY,))
    finally:
        await client.close()
    assert result.failed and search_status(result) == "error"
    assert result.error and "RuntimeError" in result.error and "private fixture" not in result.error
    assert result.warnings == (result.error,)


async def test_runtime_routing_change_misses_cached_listing(tmp_path: Path) -> None:
    asked = []

    def backend(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["q"])
        return httpx.Response(200, json={"results": [{"url": URL, "title": QUERY}]})

    cache = SQLiteCache(tmp_path / "cache.db")
    gate = PolicyGate(Settings(), resolver=public_dns)
    client = SearxngClient(gate=gate, cache=cache, transport=httpx.MockTransport(backend))
    try:
        opts = SearchOptions(max_results=1, engines="one")
        assert not (await client.search(QUERY, opts)).cached
        (hearth_home() / "config.toml").write_text(
            '[egress.fixture]\nproxy="http://127.0.0.1:8181"\n[routing]\nscrape="fixture"\n',
            encoding="utf-8",
        )
        assert not (await client.search(QUERY, opts)).cached
        assert (await client.search(QUERY, opts)).cached
        assert asked == [QUERY, QUERY]
    finally:
        await client.close()
        await cache.close()


async def test_listing_outlives_a_30_second_alert_without_pinning_its_body(tmp_path: Path) -> None:
    alert = page(URL, text="fixture weather alert").model_copy(
        update={"tier": "adapter", "meta": {"official_weather": "alerts"}}
    )
    now = alert.fetched_at.timestamp()
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now)
    opts = SearchOptions(max_results=1, scrape_top=1, engines="one")
    await cache.put(URL, ScrapeOptions(), alert)
    settings = Settings()
    gate = PolicyGate(settings, resolver=public_dns)
    async with Reader(settings, gate=gate, cache=cache) as reader:
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, json={"results": [{"url": URL, "title": QUERY}]})
        )
        client = SearxngClient(engine=reader, gate=gate, cache=cache, transport=transport)
        try:
            first = await client.search(QUERY, opts)
            assert (
                first.results[0].document and first.results[0].document.markdown == alert.markdown
            )
            now += 30
            again = await client.search(QUERY, opts)
            assert (
                again.cached
                and again.results[0].document
                and again.results[0].document.status == "blocked"
            )
            assert reader.reads == 1
        finally:
            await client.close()
            await cache.close()


async def test_redirected_attachment_rechecks_its_final_host(tmp_path: Path) -> None:
    settings = Settings()
    cache = SQLiteCache(tmp_path / "cache.db")
    gate = PolicyGate(settings, resolver=public_dns)
    destination = "https://sub.example-forum.com/redirected"
    original = page(URL, text="fixture redirect body").model_copy(update={"final_url": destination})
    await cache.put(URL, ScrapeOptions(), original)
    async with Reader(settings, gate=gate, cache=cache) as reader:
        reader.status = "error"
        client = SearxngClient(
            engine=AdmittedEngine(reader, gate),
            gate=gate,
            cache=cache,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"results": [{"url": URL, "title": QUERY}]})
            ),
        )
        try:
            opts = SearchOptions(scrape_top=1, max_results=1, engines="one")
            first = await client.search(QUERY, opts)
            assert (
                first.results[0].document
                and first.results[0].document.markdown == original.markdown
            )
            (hearth_home() / "config.toml").write_text(
                '[[policy]]\nhost="sub.example-forum.com"\ndeny=true\n', encoding="utf-8"
            )
            second = await client.search(QUERY, opts)
            assert (
                second.cached and second.results[0].document and not second.results[0].document.ok
            )
        finally:
            await client.close()
            await cache.close()


@pytest.mark.parametrize("dns", ["error", "empty", "private", "deny-during-error"])
async def test_cached_redirect_during_dns_failure(tmp_path: Path, dns: str) -> None:
    destination = "https://www.example-forum.com/docs"

    async def resolve(host: str) -> tuple[str, ...]:
        if host != "www.example-forum.com":
            return await public_dns(host)
        if dns == "deny-during-error":
            (hearth_home() / "config.toml").write_text(
                '[[policy]]\nhost="www.example-forum.com"\ndeny=true\n', encoding="utf-8"
            )
        if dns in {"error", "deny-during-error"}:
            raise OSError("fixture resolver unavailable")
        return () if dns == "empty" else ("127.0.0.1",)

    settings = Settings()
    gate = PolicyGate(settings, resolver=resolve)
    cache = SQLiteCache(tmp_path / "cache.db")
    doc = page(URL, text="stored redirect body").model_copy(update={"final_url": destination})
    options = ScrapeOptions(fallback=False)
    await cache.put(URL, options, doc)
    async with Reader(settings, gate=gate, cache=cache) as engine:
        engine.status = "error"
        answer = await engine.scrape(URL, options)
        if dns in {"error", "empty"}:
            assert answer.cached and answer.markdown == doc.markdown and engine.reads == 0
        else:
            assert not answer.cached and not answer.ok and engine.reads == 1
        outbound = await gate.allows(destination)
        assert not outbound.allowed
        if dns in {"error", "empty"}:
            assert outbound.reason == "DNS resolution failed for www.example-forum.com"


async def test_cached_listing_from_before_phrase_ranking(tmp_path: Path) -> None:
    query = '"solar panel"'
    first = SearchResult(title="Repair costs", url=URL)
    second = SearchResult(title="Solar panel repair", url=URL + "/panel")
    options = SearchOptions(engines="one", max_results=2)
    cache = SQLiteCache(tmp_path / "cache.db")
    client = SearxngClient(
        cache=cache, transport=httpx.MockTransport(lambda req: pytest.fail("cache miss"))
    )
    try:
        await cache.put_search(
            query,
            options,
            SearchResponse(query=query, results=(first, second)),
            status_of=search_status,
            endpoint=client.settings.searxng_url,
        )
        hit = await client.search(query, options)
        assert hit.cached and [r.url for r in hit.results] == [second.url, first.url]
    finally:
        await client.close()
        await cache.close()


async def test_cached_reply_checks_its_own_rows_for_quoted_phrases(tmp_path: Path) -> None:
    query = '"Solar Power"'
    options = SearchOptions(engines="one")
    cache = SQLiteCache(tmp_path / "cache.db")
    client = SearxngClient(
        cache=cache, transport=httpx.MockTransport(lambda req: pytest.fail("cache miss"))
    )
    try:
        for title in ("Solar panels", "Solar-power plants"):
            await cache.put_search(
                query,
                options,
                SearchResponse(query=query, results=(SearchResult(title=title, url=URL),)),
                status_of=search_status,
                endpoint=client.settings.searxng_url,
            )
            hit = await client.search(query, options)
            assert hit.cached
            assert hit.warnings == (
                ("No result contains the quoted phrase «Solar Power».",)
                if title == "Solar panels"
                else ()
            )
    finally:
        await client.close()
        await cache.close()
