import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache import maintenance as cache_maintenance
from hearth.cache import store as cache_module
from hearth.cache.store import SQLiteCache, document_key
from hearth.config import CacheSettings
from hearth.engine.table.store import TableSource, TableStore
from hearth.models import (
    Diagnostics,
    Document,
    EngineHealth,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
)
from hearth.output.render import render_header
from hearth.search.health import status as search_status


def document(**updates: object) -> Document:
    return Document.model_validate(
        {
            "url": "https://example.com/",
            "final_url": "https://example.com/",
            "status": "ok",
            "markdown": "hello",
            "fetched_at": datetime.fromtimestamp(1000, UTC),
        }
        | updates
    )


async def test_clear_discards_published_table_and_preserves_pinned_read(tmp_path: Path) -> None:
    cache = SQLiteCache()
    doc = document(fetched_at=datetime.now(UTC))
    store = TableStore(doc.url, cache.settings)
    source = TableSource(
        final_url=doc.url, hops=(doc.url,), fetched_at=doc.fetched_at, encoding="utf-8", kind="text"
    )
    body = tmp_path / "body"
    body.write_bytes(b"site,rate\nElm,27")
    await store.publish(body, source)
    await cache.put(doc.url, ScrapeOptions(), doc)
    pinned = tmp_path / "pinned"
    assert await store.pin(pinned, ScrapeOptions(), 0) == source
    async with store.downloading():
        stripe = store.root / (store.key[:2] + ".lock")
        inode = stripe.stat().st_ino
        await cache.clear()
        assert not store.entry.exists()
        assert stripe.stat().st_ino == inode
    assert await cache.get(doc.url, ScrapeOptions()) is None
    assert pinned.read_bytes() == body.read_bytes()
    assert await store.pin(tmp_path / "next", ScrapeOptions(), 0) is None
    await store.publish(body, source)
    assert await store.pin(tmp_path / "next", ScrapeOptions(), 0) == source


async def test_clearing_custom_database_leaves_adjacent_directories(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "custom.db")
    other = tmp_path / "cache" / "tables" / "unrelated"
    other.mkdir(parents=True)
    await cache.clear()
    assert other.is_dir()


async def test_clear_marks_foreground_writer_for_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    connect = cache._connect
    observed = []

    def traced() -> sqlite3.Connection:
        conn = connect()

        def observe(sql: str) -> None:
            if sql == "VACUUM":
                with cache_maintenance.writer_probe(cache.path, lambda: False) as busy:
                    observed.append(busy())

        conn.set_trace_callback(observe)
        return conn

    monkeypatch.setattr(cache, "_connect", traced)
    await cache.clear()
    assert observed == [True]


@pytest.mark.parametrize("read_input", [False, True], ids=["document", "input"])
async def test_unusable_cache_directory_returns_miss(
    tmp_path: Path, read_input: bool, caplog: pytest.LogCaptureFixture
) -> None:
    directory = tmp_path / "db"
    cache = SQLiteCache(directory / "cache.db")
    directory.rename(tmp_path / "old-db")
    directory.touch()
    doc = document()
    if read_input:
        assert await cache.input_for(doc.url, ScrapeOptions(), doc) is None
    else:
        assert await cache.get(doc.url, ScrapeOptions()) is None
    assert caplog.text.count("cache_unusable") == 1


async def test_corrupt_row_falls_through_to_compatible_reading(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: 1002)
    public = document(markdown="free reading")
    paid = ScrapeOptions(fallback=True)
    free = ScrapeOptions(fallback=False)
    await cache.put(public.url, free, public)
    cache._write("documents", document_key(public.url, paid), "{", 1001, 60)
    hit = await cache.get(public.url, paid)
    assert hit and hit.markdown == public.markdown


async def test_keys_expiry_and_original_fetch_time(tmp_path: Path) -> None:
    now = [1000.0]
    cache = SQLiteCache(tmp_path / "cache.db", CacheSettings(ttl_html_s=60), clock=lambda: now[0])
    options = ScrapeOptions()
    doc = document()
    await cache.put("HTTPS://EXAMPLE.COM/?utm_source=a", options, doc)
    hit = await cache.get(doc.url, options)
    assert hit and hit.cached and hit.tier == "cache" and hit.fetched_at == doc.fetched_at
    assert await cache.get(doc.url, ScrapeOptions(mode="full")) is None
    assert await cache.get(doc.url, ScrapeOptions(include_images=True)) is None
    assert await cache.get(doc.url, ScrapeOptions(include_links=False)) is None
    assert await cache.get(doc.url, ScrapeOptions(fresh=True)) is None
    now[0] += 11
    assert await cache.get(doc.url, ScrapeOptions(max_age_s=10)) is None
    now[0] += 50
    assert await cache.get(doc.url, options) is None


async def test_client_side_routes_of_one_document_are_cached_apart(tmp_path: Path) -> None:
    # One script draws a different page for each route; a plain anchor draws the same page.
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: 1002)
    options = ScrapeOptions()
    base = "https://example.com/app.html"
    north = document(url=base + "#/north", final_url=base + "#/north", markdown="March 12.")
    south = document(url=base + "#/south", final_url=base + "#/south", markdown="April 19.")
    await cache.put(north.url, options, north)
    assert await cache.get(south.url, options) is None
    assert await cache.get(base, options) is None
    await cache.put(south.url, options, south)
    hit_north, hit_south = await cache.get(north.url, options), await cache.get(south.url, options)
    assert hit_north and hit_north.markdown == "March 12."
    assert hit_south and hit_south.markdown == "April 19."
    assert document_key(base + "?utm_source=x#/north", options) == document_key(north.url, options)
    assert document_key(base + "#top", options) == document_key(base, options)
    assert document_key(base + "#!/north", options) != document_key(north.url, options)


@pytest.mark.parametrize(
    "status", ["error", "login_wall", "consent_wall", "not_found", "unsupported"]
)
async def test_failures_not_cached(tmp_path: Path, status: str) -> None:
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: 1000)
    doc = document(status=status)
    await cache.put(doc.url, ScrapeOptions(), doc)
    assert await cache.get(doc.url, ScrapeOptions()) is None


async def test_outcome_ttls_and_thin_content(tmp_path: Path) -> None:
    now = [1000.0]
    cache = SQLiteCache(
        tmp_path / "cache.db",
        CacheSettings(ttl_html_s=1, ttl_file_s=10, ttl_blocked_s=3),
        clock=lambda: now[0],
    )
    for kind in ("pdf", "text", "json", "xml"):
        doc = document(content_type=kind)
        await cache.put(doc.url, ScrapeOptions(), doc)
        now[0] = 1002
        assert await cache.get(doc.url, ScrapeOptions()) is not None
        now[0] = 1011
        assert await cache.get(doc.url, ScrapeOptions()) is None
        now[0] = 1000
    doc = document(status="blocked")
    await cache.put(doc.url, ScrapeOptions(), doc)
    now[0] = 1002
    assert await cache.get(doc.url, ScrapeOptions()) is not None
    now[0] = 1004
    assert await cache.get(doc.url, ScrapeOptions()) is None
    await cache.put(
        doc.url, ScrapeOptions(), document(diagnostics=Diagnostics(warnings=("thin_content",)))
    )
    assert await cache.get(doc.url, ScrapeOptions()) is None


async def test_search_full_key_and_never_cache_degraded_or_empty(tmp_path: Path) -> None:
    now = [1000.0]
    cache = SQLiteCache(tmp_path / "cache.db", CacheSettings(ttl_search_s=10), clock=lambda: now[0])
    good = SearchResponse(
        query="q",
        results=(
            SearchResult(
                title="A",
                url="https://example.com",
                engines=("a", "b"),
                engine_ranks={"a": 5, "b": 1},
            ),
        ),
        engines=(EngineHealth(name="a", ok=True), EngineHealth(name="b", ok=True)),
    )
    options = SearchOptions(max_results=1)
    await cache.put_search("q", options, good, status_of=search_status)
    hit = await cache.get_search("q", options)
    assert hit is not None and hit.cached and hit.results[0].engine_ranks == {"a": 5, "b": 1}
    for changed in (
        options.model_copy(update={"site": "example.com"}),
        options.model_copy(update={"lang": "de"}),
        options.model_copy(update={"engines": "b"}),
        options.model_copy(update={"scrape_top": 1}),
    ):
        assert await cache.get_search("q", changed) is None
    now[0] += 11
    assert await cache.get_search("q", options) is None
    await cache.put_search("empty", options, SearchResponse(query="empty"), status_of=search_status)
    assert await cache.get_search("empty", options) is None
    sparse = good.model_copy(
        update={
            "results": (SearchResult(title="A", url="https://example.com", engines=("a",)),),
            "engines": (
                EngineHealth(name="a", ok=True),
                EngineHealth(name="b", ok=True, reason="no results"),
            ),
        }
    )
    short_request = SearchOptions(max_results=3)
    await cache.put_search("sparse", short_request, sparse.for_limit(3), status_of=search_status)
    assert await cache.get_search("sparse", short_request) is not None
    degraded = sparse.model_copy(
        update={
            "engines": (
                EngineHealth(name="a", ok=True),
                EngineHealth(name="b", ok=False, reason="timeout"),
            )
        }
    )
    await cache.put_search("bad", options, degraded, status_of=search_status)
    assert await cache.get_search("bad", options) is None


async def test_capacity_prunes_oldest_and_wal(tmp_path: Path) -> None:
    path = tmp_path / "cache.db"
    cache = SQLiteCache(path, CacheSettings(max_bytes=40_000), clock=lambda: 1000)
    for i in range(6):
        await cache.put(
            f"https://example.com/{i}", ScrapeOptions(), document(markdown=str(i) * 8000)
        )
    await cache.maintain()
    assert await cache.get("https://example.com/0", ScrapeOptions()) is None
    assert await cache.get("https://example.com/5", ScrapeOptions()) is not None
    assert path.stat().st_size <= 40_000
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.parametrize("warning", ["archived_copy", "open_copy"])
async def test_a_copy_read_instead_of_the_page_is_kept_only_as_long_as_a_block(
    tmp_path: Path, warning: str
) -> None:
    # The live page may open again; a copy must not stand in for it for a day.
    now = [1000.0]
    settings = CacheSettings(ttl_html_s=86_400, ttl_blocked_s=600)
    cache = SQLiteCache(tmp_path / "cache.db", settings, clock=lambda: now[0])
    doc = document(diagnostics=Diagnostics(warnings=(warning,)), meta={"read_instead": "x"})
    await cache.put(doc.url, ScrapeOptions(), doc)
    hit = await cache.get(doc.url, ScrapeOptions())
    assert hit and warning in hit.diagnostics.warnings and hit.meta["read_instead"] == "x"
    now[0] += 601
    assert await cache.get(doc.url, ScrapeOptions()) is None


async def test_a_page_the_site_says_is_gone_is_asked_again_only_after_a_while(
    tmp_path: Path,
) -> None:
    # 2026-11-19: a looping script asked for the same missing file every 1.4 s for 19 hours,
    # and every call became a request to the site.
    now = [1000.0]
    cache = SQLiteCache(
        tmp_path / "cache.db", CacheSettings(ttl_not_found_s=600), clock=lambda: now[0]
    )
    for status in (404, 410):
        gone = document(url=f"https://example.com/{status}", status="not_found", http_status=status)
        await cache.put(gone.url, ScrapeOptions(), gone)
        now[0] = 1599
        remembered = await cache.get(gone.url, ScrapeOptions())
        assert remembered is not None and remembered.cached
        assert (remembered.status, remembered.http_status) == ("not_found", status)
        # fresh=true asks the site again.
        assert await cache.get(gone.url, ScrapeOptions(fresh=True)) is None
        now[0] = 1601
        assert await cache.get(gone.url, ScrapeOptions()) is None
        now[0] = 1000.0


async def test_a_page_only_judged_missing_by_its_text_is_not_remembered(tmp_path: Path) -> None:
    # An error page served with 200 is hearth's own reading of the text, which has been
    # wrong before (a reference page quoting "page not found"); it is read again each time.
    cache = SQLiteCache(tmp_path / "cache.db", CacheSettings(), clock=lambda: 1000.0)
    for status in (200, None, 500):
        soft = document(status="not_found", http_status=status)
        await cache.put(soft.url, ScrapeOptions(), soft)
        assert await cache.get(soft.url, ScrapeOptions()) is None


@pytest.mark.parametrize(
    ("url", "meta"),
    [
        ("https://www.walmart.com/search?q=lamp", {}),
        ("https://www.target.com/c/lamps", {}),
        ("https://example-forum.com/items/lamp", {"product_source": "JSON-LD"}),
    ],
)
async def test_stock_read_expires_even_if_cached_by_older_version(
    tmp_path: Path, url: str, meta: dict[str, str]
) -> None:
    now = [1010.0]
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now[0])
    doc = document(url=url, final_url=url, markdown="Desk lamp $12.50. Pickup today.", meta=meta)
    options = ScrapeOptions()
    cache._write("documents", document_key(url, options), doc.model_dump_json(), 1000, 86400)
    cached = await cache.get(url, options)
    assert cached and render_header(cached).splitlines()[0].startswith("Cached · ")
    now[0] = 1060
    assert await cache.get(url, options) is None


async def test_legacy_home_landing_is_not_served(tmp_path: Path) -> None:
    url = "https://example-forum.com/products/lamp"
    old = document(url=url, final_url="https://example-forum.com/")
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: 1010)
    opts = ScrapeOptions()
    cache._write("documents", document_key(url, opts), old.model_dump_json(), 1000, 86400)
    assert await cache.get(url, opts) is None


@pytest.mark.parametrize(("kind", "ttl"), [("alerts", 30), ("forecast", 300)])
async def test_official_weather_expires_before_ordinary_pages(
    tmp_path: Path, kind: str, ttl: int
) -> None:
    now = [1000.0]
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now[0])
    doc = document(tier="adapter", meta={"official_weather": kind})
    options = ScrapeOptions()
    await cache.put(doc.url, options, doc)
    now[0] += ttl - 1
    assert await cache.get(doc.url, options)
    now[0] += 2
    assert await cache.get(doc.url, options) is None


async def test_a_market_record_names_its_own_cache_limit(tmp_path: Path) -> None:
    now = [1000.0]
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now[0])
    doc = document(tier="adapter", meta={"record_ttl_s": "60"})
    options = ScrapeOptions()
    await cache.put(doc.url, options, doc)
    now[0] += 59
    assert await cache.get(doc.url, options)
    now[0] += 2
    assert await cache.get(doc.url, options) is None


def test_a_reading_cached_by_other_reader_code_is_not_reused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # After an update the cache answered with pages read by the old rules for hours
    # (a library page without its facts block, "Cached · 2 h old", 2026-11-26).
    options = ScrapeOptions()
    before = document_key("https://example.com/a", options)
    monkeypatch.setattr(cache_module, "reader_epoch", lambda: "other-reader")
    assert document_key("https://example.com/a", options) != before

    (tmp_path / "distill.py").write_text("RULE = 1\n", encoding="utf-8")
    first = cache_module.source_epoch(tmp_path)
    assert first == cache_module.source_epoch(tmp_path)
    (tmp_path / "distill.py").write_text("RULE = 2\n", encoding="utf-8")
    assert cache_module.source_epoch(tmp_path) != first
    assert cache_module.source_epoch(tmp_path / "missing") == "unknown"
    # The shop catalog and marker files the reader reads are part of its source.
    markers = tmp_path / "identity.toml"
    markers.write_text('places = ["store selector"]\n', encoding="utf-8")
    second = cache_module.source_epoch(tmp_path, (markers,))
    markers.write_text('places = ["store picker"]\n', encoding="utf-8")
    assert cache_module.source_epoch(tmp_path, (markers,)) != second


@pytest.mark.parametrize("first_opt_in", [True, False])
async def test_free_read_survives_a_change_in_paid_opt_in(
    tmp_path: Path, first_opt_in: bool
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: 1001)
    first = ScrapeOptions(fallback=first_opt_in)
    second = ScrapeOptions(fallback=not first_opt_in)
    for kind, tier in (("html", "browser"), ("pdf", "direct"), ("adapter", "adapter")):
        doc = document(content_type=kind, tier=tier)
        await cache.put(doc.url, first, doc)
        reused = await cache.get(doc.url, second)
        assert reused and reused.cached and reused.fetched_at == doc.fetched_at
        assert reused.content_type == kind
        assert await cache.get(doc.url, second.model_copy(update={"fresh": True})) is None


async def test_newest_compatible_read_wins_across_existing_keys(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: 1002)
    on, off = ScrapeOptions(fallback=True), ScrapeOptions(fallback=False)
    paid = document(tier="fallback", meta={"provider": "firecrawl"})
    public = document(fetched_at=datetime.fromtimestamp(1001, UTC), markdown="public")
    for options, doc in ((on, paid), (off, public)):
        cache._write(
            "documents",
            document_key(doc.url, options),
            doc.model_dump_json(),
            doc.fetched_at.timestamp(),
            60,
        )
    for options in (on, off):
        assert (found := await cache.get(public.url, options)) and found.markdown == "public"
    # Older readers stored free successes under the opt-in as well.
    later = document(fetched_at=datetime.fromtimestamp(1002, UTC), markdown="later")
    cache._write("documents", document_key(later.url, on), later.model_dump_json(), 1002, 60)
    assert (found := await cache.get(later.url, off)) and found.markdown == "later"


async def test_incomplete_stock_reading_keeps_the_stock_freshness_limit(tmp_path: Path) -> None:
    now = 1059.0
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now)
    doc = document(
        markdown="Desk lamp $12.50. Pickup today.",
        diagnostics=Diagnostics(warnings=("incomplete: times absent",)),
    )
    options = ScrapeOptions()
    await cache.put(doc.url, options, doc)
    hit = await cache.get(doc.url, options)
    assert hit and hit.cached and hit.diagnostics.warnings == doc.diagnostics.warnings
    now += 1
    assert await cache.get(doc.url, options) is None


async def test_thin_incomplete_reading_is_asked_again(tmp_path: Path) -> None:
    # Nothing to continue from: a retry may find the page loaded.
    cache = SQLiteCache(tmp_path / "cache.db")
    doc = document(
        markdown="Loading",
        diagnostics=Diagnostics(
            warnings=("incomplete: main content is still loading", "thin_content")
        ),
    )
    await cache.put(doc.url, ScrapeOptions(), doc)
    assert await cache.get(doc.url, ScrapeOptions()) is None
