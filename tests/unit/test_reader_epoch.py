"""A change to a reading's source invalidates it, including shared extraction helpers."""

import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache import store as cache
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResponse


def test_installed_reader_inputs_produce_an_epoch() -> None:
    assert cache.reader_epoch.__wrapped__() != "unknown"


@pytest.mark.parametrize(
    "reader_input",
    [
        "temporal.py",
        "temporal_projection.py",
        "text/article_datelines.py",
        "text/period_text.py",
        "text/page_date_context.py",
        "engine/browser/ad_hosts.txt",
        "output/abstract_access_phrases.txt",
        "output/sections.py",
        "answers/passages/table_headers.py",
        "structured/tree.py",
        "cache/inputs.py",
        "offers/availability/public_page.py",
    ],
)
def test_epoch_tracks_reader_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader_input: str
) -> None:
    for name in (*cache._READER_FILES, "engine/reader.py", reader_input):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original", encoding="utf-8")
    monkeypatch.setattr(cache, "__file__", str(tmp_path / "cache/store.py"))
    # Recompute as a new daemon would, without replacing the process-wide cached value.
    epoch = cache.reader_epoch.__wrapped__
    baseline = epoch()
    assert baseline != "unknown"
    (tmp_path / "cli").mkdir()
    (tmp_path / "cli/__init__.py").write_text("changed", encoding="utf-8")
    assert epoch() == baseline
    (tmp_path / reader_input).write_text("changed", encoding="utf-8")
    assert epoch() != baseline


async def test_the_event_loop_never_reads_the_reader_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 300 files: half a second on Windows, in which the daemon answered nobody and a page read
    # in time missed its deadline.
    asked: list[threading.Thread] = []

    def epoch() -> str:
        asked.append(threading.current_thread())
        return "reader"

    monkeypatch.setattr(cache, "reader_epoch", epoch)
    store, url = cache.SQLiteCache(tmp_path / "cache.db"), "https://example.com/a"
    page = Document(
        url=url, final_url=url, status="ok", fetched_at=datetime.now(UTC), markdown="text"
    )
    found = SearchResponse(query="a", results=())
    for call in (
        store.get(url, ScrapeOptions()),
        store.put(url, ScrapeOptions(), page),
        store.input_for(url, ScrapeOptions(), page),
        store.get_search("a", SearchOptions()),
        store.put_search("a", SearchOptions(), found, status_of=lambda _: "ok"),
    ):
        asked.clear()
        await call
        assert asked and asked[0] is not threading.current_thread(), call
