import asyncio
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache import maintenance as cache_maintenance
from hearth.cache import store as cache_module
from hearth.cache.store import SQLiteCache
from hearth.config import CacheSettings
from hearth.engine.http_first.record import HostRecords
from hearth.fallback.credits import CreditLedger
from hearth.models import ScrapeOptions
from hearth.reading.focus import PDF_SEARCH
from tests.support.fake_engine import page
from tests.unit.test_cache_integrity import store_search


async def test_expiry_removes_only_stale_readings_and_their_inputs(tmp_path: Path) -> None:
    now = 1000.0
    path = tmp_path / "cache.db"
    cache = SQLiteCache(path, CacheSettings(ttl_html_s=10, ttl_search_s=10), clock=lambda: now)
    opts = ScrapeOptions()

    async def store(name: str, **updates: object) -> None:
        url = f"https://example.org/{name}"
        doc = page(url).model_copy(
            update={"fetched_at": datetime.fromtimestamp(now, UTC), **updates}
        )
        await cache.put(url, opts, doc, source=name.encode() if doc.ok else None)

    await store("expired")
    query = await store_search(cache, "https://example.org/result")
    now += 5
    await store("live")
    await store("missing", status="not_found", http_status=404)
    hosts = HostRecords(path, clock=lambda: now)
    await hosts.compared("https://example.org", True, 1)
    ledger = CreditLedger(path, clock=lambda: now)
    reservation = await ledger.reserve(10)
    assert reservation is not None
    await ledger.finish(reservation, 1, recovered=True)
    now += 5

    def durable_rows(conn: sqlite3.Connection) -> list[list[tuple[object, ...]]]:
        tables = conn.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND "
            "(name LIKE 'firecrawl_%' OR name='http_first_hosts') ORDER BY name"
        )
        return [conn.execute(f"SELECT * FROM {name}").fetchall() for (name,) in tables]

    with closing(sqlite3.connect(path)) as conn:
        before = durable_rows(conn)
        assert len(before) == 6 and all(before)
        assert await cache.get_search("q", query) is None
        await cache.maintain()
        assert conn.execute("SELECT count(*) FROM documents").fetchone() == (2,)
        assert conn.execute("SELECT body FROM document_inputs").fetchall() == [(b"live",)]
        assert conn.execute("SELECT count(*) FROM searches").fetchone() == (0,)
        assert durable_rows(conn) == before
    live = await cache.get("https://example.org/live", opts)
    missing = await cache.get("https://example.org/missing", opts)
    assert live and live.cached and missing and missing.http_status == 404
    await cache.close()


async def test_expiry_yields_between_batches_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000.0
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now)
    with closing(cache._connect()) as conn, conn:
        conn.executemany(
            "INSERT INTO searches VALUES (?, 'old', 0, 1000)", [(str(i),) for i in range(300)]
        )
    first_batch, writer_ready, finished = threading.Event(), threading.Event(), threading.Event()
    connect = cache._connect

    def traced() -> sqlite3.Connection:
        conn = connect()

        def on_statement(sql: str) -> None:
            if sql == "COMMIT" and not first_batch.is_set():
                first_batch.set()
                writer_ready.wait(5)

        conn.set_trace_callback(on_statement)
        return conn

    maintain = cache._maintain

    def observe() -> bool:
        complete = maintain()
        if complete:
            finished.set()
        return complete

    monkeypatch.setattr(cache, "_connect", traced)
    monkeypatch.setattr(cache, "_maintain", observe)
    monkeypatch.setattr(cache_module, "_MAINTENANCE_INTERVAL_S", 0.03)
    task = asyncio.create_task(cache.maintain())
    try:
        assert await asyncio.to_thread(first_batch.wait, 2)
        with cache_maintenance.writing(cache.path), closing(sqlite3.connect(cache.path)) as conn:
            writer_ready.set()
            await task
            assert 0 < conn.execute("SELECT count(*) FROM searches").fetchone()[0] < 300
            conn.execute("INSERT INTO searches VALUES ('fresh', 'new', 1000, 2000)")
            conn.commit()
        assert await asyncio.to_thread(finished.wait, 5)
        with closing(sqlite3.connect(cache.path)) as conn:
            assert conn.execute("SELECT key FROM searches").fetchall() == [("fresh",)]
    finally:
        writer_ready.set()
        await task
        await cache.close()


async def test_late_pdf_projection_cannot_restore_a_replaced_source(tmp_path: Path) -> None:
    now = 1000.0
    cache = SQLiteCache(tmp_path / "cache.db", CacheSettings(ttl_not_found_s=1), clock=lambda: now)
    opts = ScrapeOptions()
    url = "https://example.org/file.pdf"
    expanded = page(url).model_copy(
        update={"fetched_at": datetime.fromtimestamp(now, UTC), "meta": {PDF_SEARCH: "true"}}
    )
    await cache.put(url, opts, expanded, source=b"original")
    source = await cache.input_for(url, opts, expanded)
    assert source
    now += 1
    gone = expanded.model_copy(
        update={
            "meta": {},
            "status": "not_found",
            "http_status": 404,
            "fetched_at": datetime.fromtimestamp(now, UTC),
        }
    )
    await cache.put(url, opts, gone)
    now += 1
    await cache.maintain()
    await cache.put(url, opts, expanded.model_copy(update={"meta": {}}), expires=source[1])
    assert await cache.get(url, opts) is None
    await cache.close()


def test_checkpoint_retries_after_reader_releases_deleted_text(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: 1000)
    marker = "expired-query-marker"
    wal = cache.path.with_name("cache.db-wal")
    with closing(cache._connect()) as keeper, closing(cache._connect()) as reader:
        keeper.execute("INSERT INTO searches VALUES ('k', ?, 0, 1000)", (marker * 800,))
        keeper.commit()
        reader.execute("BEGIN")
        assert marker in reader.execute("SELECT payload FROM searches").fetchone()[0]
        assert marker.encode() in wal.read_bytes()
        assert not cache._maintain()
        assert keeper.execute("SELECT count(*) FROM searches").fetchone() == (0,)
        assert marker in reader.execute("SELECT payload FROM searches").fetchone()[0]
        reader.rollback()
        assert cache._maintain()
        assert marker.encode() not in cache.path.read_bytes()
        assert wal.stat().st_size == 0
