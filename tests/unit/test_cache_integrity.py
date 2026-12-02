import sqlite3
from pathlib import Path

import pytest

import hearth.cache as cache_module
from hearth.cache import SQLiteCache
from hearth.config import CacheSettings
from hearth.models import EngineHealth, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from tests.support.fake_engine import page


async def store_search(cache: SQLiteCache, url: str) -> SearchOptions:
    options = SearchOptions(max_results=1)
    sources = ("first", "second")
    response = SearchResponse(
        query="q",
        results=(SearchResult(title="a", url=url, engines=sources),),
        engines=tuple(EngineHealth(name=e, ok=True) for e in sources),
    )
    await cache.put_search("q", options, response)
    assert await cache.get_search("q", options) is not None
    return options


async def test_prune_reclaims_once_after_bulk_eviction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache.db"
    cache = SQLiteCache(path)
    for i in range(40):
        doc = page(f"https://example.com/{i}", text="x" * 8000)
        await cache.put(doc.url, ScrapeOptions(), doc)
    small = SQLiteCache(path, CacheSettings(max_bytes=64_000))
    statements: list[str] = []
    connect = small._connect

    def traced() -> sqlite3.Connection:
        connection = connect()
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(small, "_connect", traced)
    latest = page("https://example.com/latest", text="y" * 8000)
    await small.put(latest.url, ScrapeOptions(), latest)
    assert sum(sql == "VACUUM" for sql in statements) <= 1
    assert path.stat().st_size <= 64_000
    assert await small.get(latest.url, ScrapeOptions()) is not None


async def test_damaged_cache_is_a_miss_and_logs_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "broken.db"
    path.write_bytes(b"not a sqlite database")
    cache = SQLiteCache(path)
    for _ in range(2):
        assert await cache.get("https://example.com", ScrapeOptions()) is None
        assert await cache.get_search("q", SearchOptions()) is None
        await cache.put("https://example.com", ScrapeOptions(), page("https://example.com"))
    assert len(caplog.records) == 1


async def test_invalid_cached_payloads_are_misses(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "cache.db"
    cache = SQLiteCache(path)
    doc = page("https://example.com")
    await cache.put(doc.url, ScrapeOptions(), doc)
    options = await store_search(cache, doc.url)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE documents SET payload='{}'")
        conn.execute("UPDATE searches SET payload='{}'")
    for _ in range(2):
        assert await cache.get(doc.url, ScrapeOptions()) is None
        assert await cache.get_search("q", options) is None
    assert len(caplog.records) == 1


async def test_schema_version_changes_document_and_search_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    doc = page("https://example.com")
    await cache.put(doc.url, ScrapeOptions(), doc)
    options = await store_search(cache, doc.url)
    monkeypatch.setattr(cache_module, "CACHE_SCHEMA_VERSION", 999, raising=False)
    assert await cache.get(doc.url, ScrapeOptions()) is None
    assert await cache.get_search("q", options) is None
