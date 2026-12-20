"""One page, two browser-recovery settings: a newer answer recovery cannot change replaces both.

`cache/recovery.py` says which answers those are. The engine-level behaviour is in
`tests/unit/engine/test_cache_recovery_coherence.py`.
"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache.recovery import (
    recovery_independent,
    same_with_recovery,
    site_says_gone,
    supersedes_other_setting,
)
from hearth.cache.store import SQLiteCache
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.reading.focus import PDF_SEARCH

URL = "https://example.org/report.txt"
ON = ScrapeOptions(fallback=False, browser_recovery=True)
OFF = ScrapeOptions(fallback=False, browser_recovery=False)


def reading(at: float, text: str = "version", **updates: object) -> Document:
    return Document.model_validate(
        {
            "url": URL,
            "final_url": URL,
            "status": "ok",
            "tier": "direct",
            "content_type": "text",
            "markdown": f"{text} {int(at)}",
            "fetched_at": datetime.fromtimestamp(at, UTC),
        }
        | updates
    )


def gone(at: float, status: int = 404) -> Document:
    return reading(at, status="not_found", http_status=status, markdown="")


def blocked(at: float) -> Document:
    block = BlockInfo(kind="cloudflare_challenge", evidence="check", suggestion="stop")
    return reading(at, status="blocked", block=block, markdown="")


def cache_at(tmp_path: Path, now: float = 1100.0) -> SQLiteCache:
    return SQLiteCache(tmp_path / "cache.db", clock=lambda: now)


async def served(cache: SQLiteCache, options: ScrapeOptions) -> str | None:
    found = await cache.get(URL, options)
    return None if found is None else found.markdown or str(found.http_status)


@pytest.mark.parametrize(
    ("older", "newer"), [(ON, OFF), (OFF, ON)], ids=["on_then_off", "off_then_on"]
)
@pytest.mark.parametrize(
    "answer", [reading(1050), gone(1050), gone(1050, 410)], ids=["ok", "404", "410"]
)
async def test_a_newer_answer_replaces_the_other_settings_older_reading(
    tmp_path: Path, older: ScrapeOptions, newer: ScrapeOptions, answer: Document
) -> None:
    cache = cache_at(tmp_path)
    try:
        await cache.put(URL, older, reading(1000))
        await cache.put(URL, newer, answer)
        assert await served(cache, older) is None
        assert await served(cache, newer) == (answer.markdown or str(answer.http_status))
    finally:
        await cache.close()


@pytest.mark.parametrize(
    "older_answer", [reading(1000), blocked(1000), gone(1000)], ids=["ok", "block", "404"]
)
async def test_a_newer_ok_reading_replaces_whatever_the_other_setting_remembered(
    tmp_path: Path, older_answer: Document
) -> None:
    cache = cache_at(tmp_path)
    try:
        await cache.put(URL, ON, older_answer)
        await cache.put(URL, OFF, reading(1050))
        assert await served(cache, ON) is None and await served(cache, OFF) == "version 1050"
    finally:
        await cache.close()


@pytest.mark.parametrize(
    "answer",
    [
        blocked(1050),
        reading(1050, tier="browser_recovery"),
        reading(1050, tier="browser_http"),
        reading(1050, diagnostics=Diagnostics(warnings=("archived_copy",))),
        reading(1050, diagnostics=Diagnostics(warnings=("open_copy",))),
        reading(1050, diagnostics=Diagnostics(warnings=("incomplete: cut",))),
        reading(1050, meta={"read_instead": "https://example.org/copy"}),
    ],
    ids=["block", "recovered", "browser_http", "archive", "open_copy", "incomplete", "copy"],
)
async def test_an_answer_recovery_could_change_leaves_the_other_settings_reading(
    tmp_path: Path, answer: Document
) -> None:
    cache = cache_at(tmp_path)
    try:
        await cache.put(URL, ON, reading(1000))
        await cache.put(URL, OFF, answer)
        assert await served(cache, ON) == "version 1000"
        assert await cache.get(URL, OFF) is not None
    finally:
        await cache.close()


async def test_a_reading_that_began_earlier_does_not_replace_a_newer_one_of_the_other_setting(
    tmp_path: Path,
) -> None:
    cache = cache_at(tmp_path)
    try:
        await cache.put(URL, OFF, reading(1050))
        await cache.put(URL, ON, reading(1000))
        assert await served(cache, ON) is None and await served(cache, OFF) == "version 1050"
    finally:
        await cache.close()


async def test_other_views_of_the_page_keep_their_own_readings(tmp_path: Path) -> None:
    cache = cache_at(tmp_path)
    links = ScrapeOptions(fallback=False, browser_recovery=True, include_links=False)
    try:
        await cache.put(URL, links, reading(1000, "bare"))
        await cache.put(URL, OFF, reading(1050))
        assert await served(cache, links) == "bare 1000"
    finally:
        await cache.close()


async def test_the_reading_of_a_pdf_searched_for_a_query_is_replaced_too(tmp_path: Path) -> None:
    cache = cache_at(tmp_path)
    searched = reading(1000, content_type="pdf", meta={PDF_SEARCH: "true"})
    try:
        await cache.put(URL, ON, searched, source=b"%PDF")
        await cache.put(URL, OFF, gone(1050))
        with closing(sqlite3.connect(cache.path)) as conn:
            assert conn.execute("SELECT count(*) FROM document_inputs").fetchone() == (0,)
            assert conn.execute("SELECT count(*) FROM documents").fetchone() == (1,)
    finally:
        await cache.close()


async def test_a_reading_the_server_forbade_keeping_is_not_stored_and_replaces_older_ones(
    tmp_path: Path,
) -> None:
    cache = cache_at(tmp_path)
    try:
        await cache.put(URL, ON, reading(1000), source=b"bytes")
        await cache.put(URL, OFF, reading(1010))
        await cache.put(URL, ON, reading(1050), storable=False)
        assert await served(cache, ON) is None and await served(cache, OFF) is None
        with closing(sqlite3.connect(cache.path)) as conn:
            assert conn.execute("SELECT count(*) FROM document_inputs").fetchone() == (0,)
        # A reading that began earlier than a stored one leaves it alone.
        await cache.put(URL, ON, reading(1070))
        await cache.put(URL, OFF, reading(1060), storable=False)
        assert await served(cache, ON) == "version 1070"
    finally:
        await cache.close()


async def test_an_unstorable_reading_that_is_asked_again_each_time_stores_nothing(
    tmp_path: Path,
) -> None:
    cache = cache_at(tmp_path)
    try:
        await cache.put(URL, ON, reading(1000), storable=False)
        assert await cache.stats() == {
            "documents": 0,
            "searches": 0,
            "bytes": pytest.approx(0, abs=10**6),
        }
    finally:
        await cache.close()


def test_which_answers_recovery_cannot_change() -> None:
    assert same_with_recovery(reading(1)) and recovery_independent(reading(1))
    assert site_says_gone(gone(1)) and recovery_independent(gone(1, 410))
    assert not recovery_independent(blocked(1))
    # hearth's own reading of an error page is read again each time; it is not the site's answer.
    assert not site_says_gone(reading(1, status="not_found", http_status=200))
    assert not site_says_gone(gone(1, 500))
    assert supersedes_other_setting(reading(1))
    assert not supersedes_other_setting(
        reading(1, diagnostics=Diagnostics(warnings=("incomplete: x",)))
    )
