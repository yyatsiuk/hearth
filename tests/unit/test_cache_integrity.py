import asyncio
import sqlite3
import threading
from pathlib import Path

import pytest

import hearth.cache.store as cache_module
from hearth.cache import maintenance as cache_maintenance
from hearth.cache.store import SQLiteCache
from hearth.config import CacheSettings
from hearth.models import EngineHealth, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from hearth.search.health import status as search_status
from tests.support.fake_engine import page


async def store_search(cache: SQLiteCache, url: str) -> SearchOptions:
    options = SearchOptions(max_results=1)
    sources = ("first", "second")
    response = SearchResponse(
        query="q",
        results=(SearchResult(title="a", url=url, engines=sources),),
        engines=tuple(EngineHealth(name=e, ok=True) for e in sources),
    )
    await cache.put_search("q", options, response, status_of=search_status)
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
    assert "VACUUM" not in statements
    await small.maintain()
    assert sum(sql == "VACUUM" for sql in statements) == 1
    assert path.stat().st_size <= 64_000
    assert await small.get(latest.url, ScrapeOptions()) is not None


async def test_interrupted_compaction_retries_without_another_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache.db"
    cache = SQLiteCache(path, CacheSettings(max_bytes=128_000))
    opts = ScrapeOptions()
    for i in range(40):
        doc = page(f"https://example.com/{i}", text="x" * 8000)
        await cache.put(doc.url, opts, doc)
    # A restarted daemon with an over-cap file schedules a check even without a write.
    await cache.close()
    restarted = SQLiteCache(path, cache.settings)
    finished = threading.Event()
    maintain = restarted._maintain

    def observe() -> bool:
        complete = maintain()
        if complete:
            finished.set()
        return complete

    monkeypatch.setattr(restarted, "_maintain", observe)
    monkeypatch.setattr(cache_module, "_MAINTENANCE_INTERVAL_S", 0.01)
    try:
        with cache_maintenance.writing(path):  # a different cache user owns the write
            await restarted.maintain()
            assert path.stat().st_size > restarted.settings.max_bytes
        assert await asyncio.to_thread(finished.wait, 5)
        assert path.stat().st_size <= restarted.settings.max_bytes
        assert await restarted.get(doc.url, opts) is not None
    finally:
        await restarted.close()


async def test_writes_commit_while_one_scheduled_pass_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    entered, release = threading.Event(), threading.Event()
    passes = 0

    def slow_prune(conn: sqlite3.Connection) -> bool:
        nonlocal passes
        passes += 1
        entered.set()
        assert release.wait(5)
        return True

    monkeypatch.setattr(cache_module, "_MAINTENANCE_INTERVAL_S", 0.01)
    monkeypatch.setattr(cache, "_prune", slow_prune)
    first, second = (page(f"https://example.com/{i}") for i in range(2))
    opts = ScrapeOptions()
    try:
        await asyncio.wait_for(cache.put(first.url, opts, first), 1)
        assert await asyncio.to_thread(entered.wait, 1)
        await asyncio.wait_for(cache.put(second.url, opts, second), 1)
        # A separate connection can already continue both reads.
        other = SQLiteCache(cache.path)
        for doc in (first, second):
            assert await other.get(doc.url, opts) is not None
        await asyncio.sleep(0.04)
        assert passes == 1
        closing = asyncio.create_task(cache.close())
        await asyncio.sleep(0)
        assert not closing.done()
    finally:
        release.set()
        await cache.close()
    await closing
    assert passes == 1
    assert await other.get(second.url, opts) is not None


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
