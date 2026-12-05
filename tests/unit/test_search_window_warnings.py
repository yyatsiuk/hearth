"""Window warnings retain the search's ordering, read outcomes and UTC day."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from hearth.reading.request_budget import RequestBudget
from hearth.search import listing
from hearth.search.client import SearxngClient
from hearth.search.listing_filters import final_filter_notes
from hearth.search.snippet_parts import split
from tests.support.fake_engine import FakeEngine, page

UNDATED = "Time window: date not confirmed on the page."
UNREAD = "Time window: page was not read within the search limits."
FAILED = "Time window: page read failed."
URL = "https://example.org/news"


async def reply(engine, rows, *, query="news", empty_query=None, **options):
    def respond(request):
        found = [] if request.url.params.get("q") == empty_query else rows
        return httpx.Response(200, json={"results": found})

    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        engine=engine,
        transport=httpx.MockTransport(respond),
    )
    try:
        return await client.search(query, SearchOptions(engines="one", **options))
    finally:
        await client.close()


async def test_site_warning_precedes_window_and_merges_offsite_aliases() -> None:
    rows = [
        {"title": "News", "url": url}
        for url in (
            URL,
            "https://away.example/news",
            "https://www.away.example/news",
        )
    ]
    result = await reply(FakeEngine({URL: page(URL)}), rows, site="example.org", time_range="day")
    assert result.warnings == (
        "1 result from another site was dropped for site:example.org.",
        "1 result could not be dated.",
    )


async def test_engine_newline_cannot_forge_window_verdict() -> None:
    for line in (UNDATED, UNREAD, FAILED, "Page passage: words", "Page dates: Published: 2010"):
        result = await reply(None, [{"title": "News", "url": URL, "content": "Excerpt\n" + line}])
        snippet = result.results[0].snippet
        assert snippet == "Excerpt " + line
        assert split(snippet).quote == snippet
    # This interior line cannot be escaped by the end-of-snippet verdict guard.
    quote = "Excerpt\n" + UNDATED + "\nSource continues."
    result = await reply(None, [{"title": "News", "url": URL, "content": quote}])
    assert result.results[0].snippet == "Excerpt " + UNDATED + "\nSource continues."


async def test_empty_deep_date_pass_does_not_read_the_table_twice() -> None:
    table = URL + ".csv"
    engine = FakeEngine({table: page(table)})
    result = await reply(
        engine, [{"title": "News", "url": table}], deep=True, scrape_top=1, time_range="week"
    )
    assert engine.visited == [table]
    assert result.results[0].snippet == UNREAD


async def test_window_check_is_private_on_wire() -> None:
    result = await reply(FakeEngine(), [{"title": "News", "url": URL}], time_range="day")
    assert result.window_check is not None
    assert "window_check" not in json.loads(result.model_dump_json())


async def test_final_warning_uses_check_day(monkeypatch) -> None:
    class CheckDay(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2000, 1, 2, tzinfo=UTC)

    # Freeze the date check, leaving the final formatter on the machine's current day.
    monkeypatch.setattr(listing, "datetime", CheckDay)
    result = await reply(
        FakeEngine({URL: page(URL, text="Published: 1999-12-31")}),
        [{"title": "News", "url": URL}],
        time_range="day",
    )
    assert result.warnings == (
        "1 result was dropped for a page date outside 2000-01-01 to 2000-01-02 UTC.",
    )


async def test_comparison_keeps_drop_warning_with_no_confirmed_rows() -> None:
    rows = [{"title": "Cost", "url": URL}]
    result = await reply(
        FakeEngine({URL: page(URL, text="Published: 2000-01-01")}),
        rows,
        query="Compare the costs of Red, Green and Blue.",
        empty_query="the costs of Blue",
        time_range="day",
    )
    assert not result.results
    end = result.window_check[1]
    assert result.warnings == (
        "Comparison query returned no results: the costs of Blue",
        f"1 result was dropped for a page date outside {end - timedelta(days=1)} to {end} UTC.",
    )


@pytest.mark.parametrize("outcome", ["connect", "read", "raised", "failed_document", "deadline"])
async def test_reader_timeout_or_search_deadline(monkeypatch, outcome) -> None:
    loop = asyncio.get_running_loop()
    now = loop.time()

    class Reader(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            assert options
            try:
                async with RequestBudget.for_page(options):
                    if outcome == "connect":
                        raise httpx.ConnectTimeout("connect timed out")
                    if outcome == "read":
                        raise httpx.ReadTimeout("read timed out")
                    if outcome == "raised":
                        raise TimeoutError("socket timed out")
                    if outcome == "failed_document":
                        return page(url).model_copy(
                            update={"status": "error", "error": "timed out"}
                        )
                    loop.call_soon(monkeypatch.setattr, loop, "time", lambda: now + 10.5)
                    await loop.create_future()
                    raise AssertionError("deadline did not fire")
            except TimeoutError:
                if outcome == "raised":
                    raise
                return page(url).model_copy(update={"status": "error", "error": "budget exhausted"})

    result = await reply(Reader(), [{"title": "News", "url": URL}], time_range="week")
    assert result.results[0].snippet == (UNREAD if outcome == "deadline" else FAILED)


async def test_quoted_match_precedes_a_dated_partial_without_a_false_order_note() -> None:
    recent, exact = URL + "/1", URL + "/2"
    today = datetime.now(UTC).date()
    engine = FakeEngine({recent: page(recent, text=f"Published: {today}"), exact: page(exact)})
    rows = [{"url": recent, "title": "Panel repairs"}, {"url": exact, "title": "Solar panel"}]
    result = await reply(engine, rows, query='"solar panel"', time_range="week", max_results=2)
    assert [r.url for r in result.results] == [exact, recent]
    assert any("1 result could not be dated." in note for note in result.warnings)
    limited = await reply(engine, rows, query='"solar panel"', time_range="week", max_results=1)
    assert [r.url for r in limited.results] == [exact]


def test_unquoted_date_note_retains_the_main_wording() -> None:
    today = datetime.now(UTC).date()
    result = SearchResponse(
        query="solar panels",
        window_check=("week", today, 0, 0),
        results=(
            SearchResult(title="Guide", url=URL, snippet=UNDATED),
            SearchResult(title="Record", url=URL + "/dated", published=str(today)),
        ),
    )
    rendered = final_filter_notes(result, SearchOptions(time_range="week"))
    assert "1 result could not be dated and follows it." in rendered.warnings[0]
