"""Which result pages a window reads, and what the caller sees when a read is missing."""

import asyncio
from datetime import UTC, date, datetime

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import (
    BlockInfo,
    Document,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
)
from hearth.reading.timing import timing_scope
from hearth.search import budget, listing, listing_filters
from hearth.search.client import SearxngClient
from hearth.search.fusion import FusedResult
from hearth.search.listing_filters import window_notes
from hearth.search.output import render_search
from hearth.search.parsing import site_word_match
from hearth.search.snippet_parts import SnippetParts, joined, split
from tests.support.fake_engine import FakeEngine, page

READ = "Time window: date not confirmed on the page."
UNREAD = "Time window: page was not read within the search limits."
FAILED = "Time window: page read failed."


def url(index: int) -> str:
    return f"https://example.org/post-{index}"


async def search(
    engine: FakeEngine | None, size: int, limit: int, **kwargs: object
) -> SearchResponse:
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


async def test_completed_read_without_date() -> None:
    reply = await search(FakeEngine({url(0): page(url(0))}), 1, 1, time_range="week")
    assert reply.results[0].snippet == READ
    assert reply.warnings == ("1 result could not be dated.",)


@pytest.mark.parametrize("deep", [False, True])
async def test_no_reader_uses_main_label(deep: bool) -> None:
    reply = await search(None, 2, 2, time_range="week", deep=deep)
    assert [r.snippet for r in reply.results] == [READ, READ]
    assert "2 results could not be dated." in reply.warnings


async def test_unsubmitted_row_keeps_its_place_and_has_limit_label() -> None:
    engine = FakeEngine({url(i): page(url(i)) for i in range(11)})
    reply = await search(engine, 11, 11, time_range="week")
    assert url(10) not in engine.visited
    assert reply.results[-1].snippet == UNREAD
    assert reply.warnings == (
        "10 results could not be dated. 1 page was not read within the search limits.",
    )


@pytest.mark.parametrize("arrived", [False, True])
async def test_cancelled_at_limit_is_unread_even_after_page_arrives(monkeypatch, arrived) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + 12
    cancelled = []

    class Reader(FakeEngine):
        async def scrape(self, address: str, options: ScrapeOptions | None = None) -> Document:
            timing = timing_scope.get()
            assert timing is not None
            if arrived:
                with timing.site.measure():
                    timing.retained_document = page(address, text="Published: 2010-01-01")
            loop.call_soon(monkeypatch.setattr, loop, "time", lambda: end)
            try:
                await loop.create_future()
                raise AssertionError("unfinished read returned")
            finally:
                cancelled.append(address)

    reply = await search(Reader(), 1, 1, time_range="week", deep=True)
    assert cancelled == [url(0)]
    assert reply.results[0].snippet == UNREAD
    assert "1 page was not read within the search limits." in reply.warnings
    assert reply.results[0].page.reason == ("site_started" if arrived else "unknown_phase")


@pytest.mark.parametrize(
    "outcome",
    [
        "http_429",
        "rate_limited",
        "host_pause",
        "not_rendered",
        "bot_check",
        "unreachable",
        "exception",
        "timeout_exception",
    ],
)
async def test_refused_or_errored_read_label(outcome: str) -> None:
    class Reader(FakeEngine):
        async def scrape(self, address: str, options: ScrapeOptions | None = None) -> Document:
            if outcome == "exception":
                raise OSError
            if outcome == "timeout_exception":
                raise TimeoutError
            block = BlockInfo(kind=outcome, evidence="fixture", suggestion="Try later.")
            return page(address).model_copy(
                update={
                    "status": "error" if outcome == "unreachable" else "blocked",
                    "block": block,
                }
            )

    reply = await search(Reader(), 1, 1, time_range="week")
    assert reply.results[0].snippet == FAILED
    assert reply.warnings == ("1 page read failed.",)


@pytest.mark.parametrize(
    ("line", "extra"),
    [
        (READ, ". More text"),
        (UNREAD, " More text"),
        (FAILED, " line."),
        (READ, "; unknown suffix."),
        (UNREAD, "\nother words"),
        (FAILED, "?"),  # The final period must be literal.
    ],
)
def test_label_lookalike_is_ordinary_text(line: str, extra: str) -> None:
    text = "Source quote\n" + line.removesuffix(".") + extra
    assert split(text).quote == text
    assert split(text).window == ""


async def test_window_day_is_taken_after_the_read(monkeypatch) -> None:
    day = 4

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, day, tzinfo=UTC)

    class Midnight(FakeEngine):
        async def scrape(self, address: str, options: ScrapeOptions | None = None) -> Document:
            nonlocal day
            day = 5
            return page(address, text="Published: 2026-12-05")

    monkeypatch.setattr(listing, "datetime", Clock, raising=False)
    monkeypatch.setattr(listing_filters, "datetime", Clock)
    result = await search(Midnight(), 1, 1, time_range="day")
    assert [r.published for r in result.results] == ["2026-12-05"]
    assert result.warnings == ("1 result has a page date inside 2026-12-04 to 2026-12-05 UTC.",)


@pytest.mark.parametrize("limit,expected", [(5000, 1000), (800, 200)])
def test_batch_cuts_keep_labels(monkeypatch, limit, expected) -> None:
    row = SearchResult(url=url(0), title="News", snippet="q" * 10000 + "\n" + FAILED)
    monkeypatch.setattr(budget, "QUERY_BUDGET_BYTES", limit)
    short = budget.bound_batch_response(SearchResponse(query="news", results=(row,)))
    assert short.results[0].snippet == "q" * expected + "\n" + FAILED


def test_compact_batch_preserves_ordinary_snippet_prefix(monkeypatch) -> None:
    row = SearchResult(url=url(0), title="News", snippet="Quote\nPage passage: " + "p" * 10000)
    monkeypatch.setattr(budget, "QUERY_BUDGET_BYTES", 800)
    reply = budget.bound_batch_response(SearchResponse(query="news", results=(row,)))
    assert reply.results[0].snippet == row.snippet[:200]


def test_window_warning_counts_all_five_states_once() -> None:
    rows = tuple(
        SearchResult(url=url(i), title="News", snippet=text)
        for i, text in enumerate(["", READ, FAILED, FAILED, UNREAD, UNREAD])
    )
    assert window_notes(rows, 2, "day", today=date(2026, 12, 4)) == (
        "1 result has a page date inside 2026-12-03 to 2026-12-04 UTC. "
        "1 result could not be dated and follows it. "
        "2 results were dropped for a page date outside 2026-12-03 to 2026-12-04 UTC. "
        "2 pages were not read within the search limits. 2 page reads failed.",
    )


@pytest.mark.parametrize("label", [UNREAD, FAILED])
def test_source_quotes_cannot_supply_a_new_label(label: str) -> None:
    for quote in (label, "Source\n" + label):
        row = FusedResult(SearchResult(url=url(0), title="News", snippet=quote), ranks=()).listing()
        assert not split(row.snippet).window
        assert row.snippet.split() == quote.split()
        passage = joined(SnippetParts("Quote", quote))
        assert not split(passage).window
        assert split(passage).passage.split() == quote.split()


async def test_trimmed_batch_counts_only_returned_rows(monkeypatch) -> None:
    result = await search(FakeEngine({url(0): page(url(0))}), 2, 2, time_range="week")
    too_long = result.results[1].model_copy(update={"url": url(1) + "x" * 8200})
    monkeypatch.setattr(budget, "QUERY_BUDGET_BYTES", 5000)
    site_note = "1 result from another site was dropped for site:example.org."
    short = budget.bound_batch_response(
        result.model_copy(
            update={
                "results": (result.results[0], too_long),
                "warnings": (site_note, *result.warnings),
            }
        )
    )
    assert [r.url for r in short.results] == [url(0)]
    assert short.warnings == (
        site_note,
        "1 result could not be dated.",
        "Search results and documents truncated or omitted to fit the batch response budget.",
    )


def test_site_match_reads_the_topic_before_the_verdict() -> None:
    row = SearchResult(title="Bulletin", url=url(0), snippet=UNREAD)
    assert not site_word_match(row, frozenset({"limits"}))
    assert site_word_match(row, frozenset({"confirmed"}))


def test_publisher_only_warning_uses_its_date() -> None:
    row = SearchResult(title="News", url=url(0), published="2026-12-04")
    reply = listing_filters.final_filter_notes(
        SearchResponse(query="news", results=(row,)), SearchOptions(time_range="week")
    )
    assert len(reply.warnings) == 1 and reply.warnings[0].startswith("1 result has a page date")


def test_source_label_exposed_by_removing_a_more_marker() -> None:
    row = SearchResult(url=url(0), title="News", snippet=FAILED + " … ещё.")
    clean = FusedResult(row, ranks=(), snippet_engine="yandex").listing()
    assert split(clean.snippet).window == ""
    assert split(clean.snippet).quote.strip() == FAILED
