from datetime import date

import httpx
import pytest

from hearth.models import EngineHealth, SearchOptions, SearchResponse, SearchResult, TimeRange
from hearth.search import SearxngClient
from hearth.search.listing_filters import final_filter_notes, restrict_listings, window_start
from hearth.search.parsing import site_filter
from hearth.search_output import render_search

TODAY = date(2024, 3, 31)


@pytest.mark.parametrize(
    ("window", "today", "start"),
    [
        ("day", TODAY, date(2024, 3, 30)),
        ("week", TODAY, date(2024, 3, 24)),
        ("month", TODAY, date(2024, 2, 29)),
        ("month", date(2026, 1, 2), date(2025, 12, 2)),
        ("year", date(2024, 2, 29), date(2023, 2, 28)),
    ],
)
def test_inclusive_calendar_window(window: TimeRange, today: date, start: date) -> None:
    assert window_start(window, today) == start


def test_only_the_printed_date_is_filtered_before_the_cutoff() -> None:
    rows = tuple(
        SearchResult(title=title, url=f"https://example.org/2010/{i}", snippet=snippet, published=d)
        for i, (title, snippet, d) in enumerate(
            (
                ("Old", "Mar 15, 2024 · cached", "2024-02-28"),
                ("2010", "revised in 1990", None),
                ("First day", "Feb 29, 2024 · news", None),
                ("Future", "", "2024-04-01"),
                ("Last day", "", "2024-03-31"),
                ("Updated: 2010-01-01", "", "2008-01-01"),
                ("Month precision", "", "2024-02"),
            )
        )
    )
    for n in (2, 10):
        opts = SearchOptions(time_range="month", max_results=n)
        kept, notes = restrict_listings("news", opts, rows, site_filter("news"), today=TODAY)
        assert kept == (rows[1], rows[2], rows[4], rows[5], rows[6])
        assert len(notes) == 1 and "2 results" in notes[0] and "2024-02-29" in notes[0]
        response = SearchResponse(
            query="news",
            results=kept[:n],
            warnings=notes,
            engines=(EngineHealth(name="one", ok=True),),
        )
        assert ("Showing 5 of 10 requested." in final_filter_notes(response, opts).warnings) == (
            n == 10
        )
    assert restrict_listings("news", SearchOptions(), rows, site_filter("news")) == (rows, ())


async def test_site_words_ignore_operator_numbers_and_match_the_visible_listing() -> None:
    entries = [
        {"url": "https://docs.example.org/1er/2026", "title": "The other topic"},
        {"url": "https://docs.example.org/law", "content": "Indexed to the SmiC."},
        {"url": "https://docs.example.org/note?tag=d%C3%A9cembre"},
        {"url": "https://docs.example.org/smicroscope"},
        {"url": "https://other.example/smic"},
    ]
    client = SearxngClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": entries}))
    )
    try:
        q = "SMIC 1er décembre 2026 site:docs.example.org"
        r = await client.search(q, SearchOptions(engines="one", max_results=2))
        assert [x.url for x in r.results] == [entries[1]["url"], entries[2]["url"]]
        empty = await client.search(
            "absence the 2026", SearchOptions(engines="one", site="docs.example.org")
        )
        assert not empty.results
        assert "No page of docs.example.org matched" in render_search(empty)
        assert "without the site restriction" in render_search(empty)
    finally:
        await client.close()


def test_raw_unparsed_date_cannot_bypass_the_date_shown() -> None:
    def row(raw: str, snippet: str = "") -> SearchResult:
        return SearchResult(
            title="News", url="https://example.org/post", snippet=snippet, published=raw
        )

    unknown = row("not reported")
    rows = (row("December 1st, 2010"), row("invalid", "Mar 1, 2010 · News"), unknown)
    kept, notes = restrict_listings(
        "news", SearchOptions(time_range="week"), rows, site_filter("news"), today=TODAY
    )
    assert kept == (unknown.model_copy(update={"published": None}),)
    assert "2 results" in notes[0]


async def test_comparison_counts_expired_shared_pages_once_and_refills() -> None:
    async def backend(req: httpx.Request) -> httpx.Response:
        q = req.url.params["q"]
        item = next(color for color in ("Red", "Green", "Blue") if color in q)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://example.org/old",
                        "title": "Red Green Blue",
                        "publishedDate": "2010-01-01",
                    },
                    {"url": f"https://example.org/{item}", "title": item, "content": q},
                ]
            },
        )

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        response = await client.search(
            "Compare the costs of Red, Green and Blue.",
            SearchOptions(engines="one", max_results=3, time_range="day", site="example.org"),
        )
        assert [r.title for r in response.results] == ["Red", "Green", "Blue"]
        assert len(response.warnings) == 1 and "Dropped 1 result" in response.warnings[0]
    finally:
        await client.close()


def test_final_notices_include_a_matching_publisher_page() -> None:
    response = SearchResponse(
        query="Annual filing",
        engines=(EngineHealth(name="one", ok=True),),
        results=(SearchResult(title="Annual filing", url="https://example.org/filing"),),
    )
    result = final_filter_notes(response, SearchOptions(site="example.org", time_range="day"))
    assert result.warnings == ("Showing 1 of 10 requested.",)


def test_single_unspaced_character_matches_inside_a_title() -> None:
    result = SearchResult(title="消費税", url="https://example.org/guide")
    site = site_filter("税", "example.org")
    kept, _ = restrict_listings("税", SearchOptions(site="example.org"), (result,), site)
    assert kept == (result,)
