"""Which result pages a window reads, and what the caller sees when a read is missing."""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from hearth.search import budget
from hearth.search.client import SearxngClient
from hearth.search.output import render_search
from tests.support.fake_engine import FakeEngine, page

READ = "Time window: date not confirmed on the page."
UNREAD = "Time window: page was not read within the search limits."
FAILED = "Time window: page read failed."


def url(index: int) -> str:
    return f"https://example.org/post-{index}"


async def search(engine: FakeEngine, size: int, limit: int, **kwargs: object) -> SearchResponse:
    rows = [{"url": url(i), "title": f"News {i}"} for i in range(size)]
    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        engine=engine,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": rows})),
    )
    try:
        return await client.search(
            "news",
            SearchOptions.model_validate({"engines": "one", "max_results": limit, **kwargs}),
        )
    finally:
        await client.close()


@pytest.mark.parametrize("deep", [False, True])
async def test_reads_past_ten_to_replace_a_stale_page(deep: bool) -> None:
    old = {url(i): page(url(i), text="Published: 2010-01-01") for i in range(10)}
    engine = FakeEngine({**old, url(10): page(url(10))})
    result = await search(engine, 11, 8, time_range="week", deep=deep)
    assert engine.visited.count(url(10)) == 1
    assert [r.url for r in result.results] == [url(10)]
    assert READ in render_search(result)
    assert "1 of 8 requested pages returned" in render_search(result)


async def test_stops_at_thirty_and_keeps_the_unread_tail() -> None:
    engine = FakeEngine({url(i): page(url(i), text="Published: 2010-01-01") for i in range(35)})
    result = await search(engine, 35, 35, time_range="week")
    assert engine.visited == [url(i) for i in range(30)]
    assert [r.url for r in result.results] == [url(i) for i in range(30, 35)]
    assert render_search(result).count(UNREAD) == 5


@pytest.mark.parametrize("exception", [False, True])
async def test_failed_read_follows_read_pages_in_rank_order(exception: bool) -> None:
    class Reader(FakeEngine):
        async def scrape(self, address: str, options: ScrapeOptions | None = None) -> Document:
            if exception and address == url(0):
                raise OSError("unavailable")
            return await super().scrape(address, options)

    engine = Reader({url(1): page(url(1))})
    result = await search(engine, 3, 3, time_range="month")
    assert [r.url for r in result.results] == [url(1), url(0), url(2)]
    assert render_search(result).count(FAILED) == 2
    assert result.warnings == ("1 result could not be dated. 2 page reads failed.",)


async def test_shared_deadline_labels_unfinished_and_joins_reads(monkeypatch) -> None:
    loop = asyncio.get_running_loop()
    start = loop.time()
    advanced = []
    cancelled = []

    class Reader(FakeEngine):
        async def scrape(self, address: str, options: ScrapeOptions | None = None) -> Document:
            if address == url(1):
                return page(address)
            if not advanced:
                advanced.append(True)
                # Advance the event-loop clock past the deadline on the next turn.
                loop.call_soon(monkeypatch.setattr, loop, "time", lambda: start + 12)
            try:
                await loop.create_future()
                raise AssertionError("unfinished read returned")
            finally:
                cancelled.append(address)

    result = await search(Reader(), 3, 3, time_range="week")
    assert sorted(cancelled) == [url(0), url(2)]
    assert [r.url for r in result.results] == [url(1), url(0), url(2)]
    assert render_search(result).count(UNREAD) == 2
    assert result.warnings == (
        "1 result could not be dated. 2 pages were not read within the search limits.",
    )


async def test_timeout_document_is_unread_and_large_batch_keeps_its_label(monkeypatch) -> None:
    expired = page(url(0)).model_copy(update={"status": "error", "error": "timed out"})
    result = await search(FakeEngine({url(0): expired}), 1, 1, time_range="month")
    assert UNREAD in render_search(result)
    row = result.results[0]
    large = row.model_copy(update={"snippet": "q" * 10_000 + "\n" + row.snippet})
    monkeypatch.setattr(budget, "QUERY_BUDGET_BYTES", 5000)
    bounded = budget.bound_batch_response(result.model_copy(update={"results": (large,)}))
    assert UNREAD in render_search(bounded)
    assert result.warnings == ("1 page was not read within the search limits.",)


@pytest.mark.parametrize(("deep", "count"), [(False, 0), (True, 10)])
async def test_no_window_preserves_reads(deep: bool, count: int) -> None:
    engine = FakeEngine()
    result = await search(engine, 18, 8, deep=deep)
    assert engine.visited == [url(i) for i in range(count)]
    assert "Time window:" not in render_search(result)


async def test_replacements_share_the_initial_deadline(monkeypatch) -> None:
    loop = asyncio.get_running_loop()
    now = [loop.time()]
    monkeypatch.setattr(loop, "time", lambda: now[0])
    allowances = []

    class Reader(FakeEngine):
        async def scrape(self, address: str, options: ScrapeOptions | None = None) -> Document:
            assert options is not None
            allowances.append(options.timeout_s)
            now[0] += 6
            return page(address, text="Published: 2010-01-01")

    result = await search(Reader(), 4, 1, time_range="week")
    assert allowances == pytest.approx([10, 4])
    assert [r.url for r in result.results] == [url(2)]
    assert UNREAD in render_search(result)


@pytest.mark.parametrize("deep", [False, True])
async def test_checked_places_stop_new_reads_and_failures_share_engine_order(deep: bool) -> None:
    class Reader(FakeEngine):
        async def scrape(self, address: str, options: ScrapeOptions | None = None) -> Document:
            self.visited.append(address)
            if address == url(1):
                raise TimeoutError
            if address == url(0):
                return page(address).model_copy(update={"status": "not_found"})
            return page(address)

    engine = Reader()
    result = await search(engine, 8, 2, time_range="week", deep=deep)
    assert engine.visited == [url(i) for i in range(4)]
    assert [r.url for r in result.results] == [url(2), url(3)]
    result = await search(Reader(), 3, 3, time_range="week", deep=deep)
    assert [r.url for r in result.results] == [url(2), url(0), url(1)]
    assert FAILED in result.results[1].snippet and UNREAD in result.results[2].snippet


async def test_deep_site_search_keeps_page_only_topic_matches() -> None:
    address = url(0)
    doc = page(address, text=("Quasar measurements describe the observed spectrum. " * 40))
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 240})})
    engine = FakeEngine({address: doc})
    rows = [{"title": "Bulletin", "url": address}]
    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        engine=engine,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": rows})),
    )
    try:
        result = await client.search(
            "quasar", SearchOptions(engines="one", site="example.org", deep=True, time_range="week")
        )
    finally:
        await client.close()
    assert [r.url for r in result.results] == [address]
    assert READ in result.results[0].snippet


def test_unrelated_window_quote_does_not_hide_the_trailing_verdict() -> None:
    row = SearchResult(
        title="Bulletin", url=url(0), snippet="Time window: daily " + "x" * 800 + "\n" + UNREAD
    )
    assert UNREAD in render_search(SearchResponse(query="news", results=(row,)))


async def test_publisher_result_replaces_failed_row_before_the_warning_is_counted() -> None:
    async def augment(query, options, search_task):
        reply = await search_task
        return reply.model_copy(
            update={
                "results": (
                    SearchResult(
                        title=query, url=url(1), published=datetime.now(UTC).date().isoformat()
                    ),
                )
            }
        )

    client = SearxngClient(
        engine=FakeEngine(),
        augment=augment,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"results": [{"url": url(0), "title": "News"}]})
        ),
    )
    try:
        result = await client.search(
            "news", SearchOptions(engines="one", max_results=1, time_range="week")
        )
    finally:
        await client.close()
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("1 result has a page date inside ")
    assert "failed" not in result.warnings[0]


async def test_after_deep_ranking_the_chosen_alias_has_a_date_check() -> None:
    first, twin = "https://example.org/a", "https://www.example.org/a"
    rows = [{"url": u, "title": "News"} for u in (first, twin, url(2))]
    engine = FakeEngine({u: page(u) for u in (first, twin, url(2))})
    client = SearxngClient(
        engine=engine,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": rows})),
    )
    try:
        result = await client.search(
            "news", SearchOptions(engines="one", max_results=1, deep=True, time_range="week")
        )
    finally:
        await client.close()
    assert len(result.results) == 1 and result.results[0].url in engine.visited
    assert READ in render_search(result)
