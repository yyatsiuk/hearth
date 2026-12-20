from datetime import UTC, date, datetime

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import EngineHealth, SearchOptions, SearchResponse, SearchResult, TimeRange
from hearth.search.client import SearxngClient
from hearth.search.listing_filters import (
    final_filter_notes,
    restrict_time,
    site_listings,
    window_notes,
    window_start,
)
from hearth.search.output import render_search
from hearth.search.parsing import site_filter
from hearth.temporal import search_dates
from tests.support.fake_engine import FakeEngine, page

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


@pytest.mark.parametrize("deep", [False, True])
async def test_window_uses_page_dates_and_counts_undated_and_old_pages(deep: bool) -> None:
    today = datetime.now(UTC).date().isoformat()
    rows = [
        {
            "title": name,
            "url": f"https://example.org/{name}",
            "publishedDate": today,
            "content": f"{today} · An engine snippet",
        }
        for name in ("old", "undated", "recent", "updated", "event", "blocked")
    ]
    old, undated, recent, updated, event, blocked = (row["url"] for row in rows)
    rows[1]["content"] = f"Published: {today}\nPage dates: Updated: {today}"
    engine = FakeEngine(
        {
            old: page(old, text="Published: January 6, 2010\n\nUpdated: January 6, 2011"),
            undated: page(undated),
            event: page(event, text="# Hearing schedule\n\n## " + today),
            recent: page(recent).model_copy(update={"meta": {"published_time": today}}),
            updated: page(updated, text="Updated: " + today),
        }
    )
    client = SearxngClient(
        engine=engine,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": rows})),
    )
    try:
        plain = await client.search("news", SearchOptions(engines="one"))
        assert not engine.visited
        assert all(row.published is None for row in plain.results)
        assert "Date:" not in render_search(plain)
        reply = await client.search(
            "news", SearchOptions(engines="one", time_range="week", deep=deep)
        )
        # Dated pages first, then the three that could not be dated, in rank order.
        assert [r.url for r in reply.results] == [recent, updated, undated, event, blocked]
        assert reply.results[0].published == today and reply.results[1].published is None
        assert f"Updated: {today}" in render_search(reply)
        text = render_search(reply)
        assert "2 results have a page date inside" in text
        assert "2 results could not be dated and follow them." in text
        assert "1 result was dropped for a page date outside" in text
        # The engine's date is named on the unconfirmed ones but dates none of them.
        note = f"Time window: date not confirmed on the page; the search engine's date is {today}."
        assert text.count(note) == 2
        assert f"Time window: page read failed; the search engine's date is {today}." in text
        assert all(r.published is None for r in reply.results[2:])
        assert sorted(engine.visited) == sorted(r["url"] for r in rows)
    finally:
        await client.close()


async def test_scrape_top_reads_the_first_page_inside_the_time_window() -> None:
    old, recent = "https://example.org/old", "https://example.org/recent"
    today = datetime.now(UTC).date().isoformat()
    engine = FakeEngine(
        {
            old: page(old, text="Published: 2010-01-01"),
            recent: page(recent, text="Published: " + today),
        }
    )
    rows = [{"url": old}, {"url": recent}]
    client = SearxngClient(
        engine=engine,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": rows})),
    )
    try:
        response = await client.search(
            "news", SearchOptions(engines="one", time_range="week", scrape_top=1, max_results=1)
        )
    finally:
        await client.close()
    assert [row.url for row in response.results] == [recent]
    # Both pages are glanced at for dates. Only the surviving result gets a full read.
    assert engine.visited == [old, recent, recent]


def test_related_story_datelines_do_not_date_the_article() -> None:
    url = "https://example.org/older"
    card = "[New article](https://example.org/new-article)\n\nPublished: November 28, 2026"
    row = SearchResult(title="An older article", url=url)
    for sidebar, meta, dropped in (
        ("## Related stories\n\n" + card, {"published_time": "2020-03-07"}, True),
        ("## Related stories\n\n" + card, {}, False),
        (card, {}, False),
    ):
        doc = page(url, text="An older article\n\n" + sidebar).model_copy(
            update={"title": row.title, "meta": meta}
        )
        kept, outside = restrict_time((row,), "month", {url: doc}, today=date(2026, 12, 1))
        notes = window_notes(kept, outside, "month", today=date(2026, 12, 1))
        # A sidebar date never dates the page: a page dated outside is dropped, any other
        # is kept after the dated ones with its date unconfirmed and never labelled.
        assert len(notes) == 1
        if dropped:
            assert not kept and "dropped for a page date outside" in notes[0]
        else:
            assert [r.published for r in kept] == [None] and "could not be dated" in notes[0]
            assert "date not confirmed on the page" in kept[0].snippet

    footer = "## About this page\n\nPublished: November 29, 2026"
    doc = page(url, text="## Related stories\n\n" + card + "\n\n" + footer).model_copy(
        update={"meta": {"published_time": "2020-03-07"}}
    )
    kept, _ = restrict_time((row,), "month", {url: doc}, today=date(2026, 12, 1))
    assert kept[0].published == "2026-11-29"


def test_a_dated_permalink_needs_its_matching_article_heading_and_byline() -> None:
    address = "https://example.org/2026/11/27/announcement"
    doc = page(address, text="## Release notes\n\nNov. 27, 2026 · The Editorial Team").model_copy(
        update={"title": "Release notes | Project news"}
    )
    assert [(v.kind, v.period.label) for v in search_dates(doc)] == [("Published", "2026-11-27")]
    for changes in (
        {"title": "Archive"},
        {"final_url": "https://example.org/2026/11/26/announcement"},
        {"markdown": "## Release notes\n\nNov. 27, 2026 · Conference Hall"},
        {"markdown": "## Nov. 27, 2026"},
        {"meta": {"read_instead": "https://example.org/archived"}},
    ):
        assert not search_dates(doc.model_copy(update=changes))


async def test_site_words_ignore_operator_numbers_and_match_the_visible_listing() -> None:
    entries = [
        {"url": "https://docs.example.org/1er/2026", "title": "The other topic"},
        {"url": "https://docs.example.org/law", "content": "Indexed to the SmiC."},
        {"url": "https://docs.example.org/note?tag=d%C3%A9cembre"},
        {"url": "https://docs.example.org/smicroscope"},
        {"url": "https://other.example/smic"},
    ]
    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": entries})),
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


async def test_comparison_counts_expired_shared_pages_once_and_refills() -> None:
    async def backend(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/config":
            return httpx.Response(200, json={"engines": []})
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

    today = datetime.now(UTC).date().isoformat()
    addresses = [f"https://example.org/{name}" for name in ("Red", "Green", "Blue")]
    engine = FakeEngine({url: page(url, text="Published: " + today) for url in addresses})
    # The default 2 s between search starts is not what this test checks.
    client = SearxngClient(
        SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend), engine=engine
    )
    try:
        response = await client.search(
            "Compare the costs of Red, Green and Blue.",
            SearchOptions(engines="one", max_results=3, time_range="day", site="example.org"),
        )
        assert [r.title for r in response.results] == ["Red", "Green", "Blue"]
        # The engine's 2010 date is not evidence about the page and the page is not
        # readable. It falls outside the reply, whose warning counts only the shown pages.
        assert len(response.warnings) == 1
        assert "page read failed" not in response.warnings[0]
        assert "3 results have a page date inside" in response.warnings[0]
        assert sorted(engine.visited) == sorted([*addresses, "https://example.org/old"])
    finally:
        await client.close()


def test_one_matching_publisher_page_in_a_time_window_needs_no_warning() -> None:
    response = SearchResponse(
        query="Annual filing",
        engines=(EngineHealth(name="one", ok=True),),
        results=(SearchResult(title="Annual filing", url="https://example.org/filing"),),
    )
    result = final_filter_notes(response, SearchOptions(site="example.org", time_range="day"))
    assert result.warnings == ()
    assert render_search(result).startswith("Search: Annual filing\n")


def test_single_unspaced_character_matches_inside_a_title() -> None:
    result = SearchResult(title="消費税", url="https://example.org/guide")
    site = site_filter("税", "example.org")
    kept = site_listings("税", (result,), site)
    assert kept == (result,)


def test_translations_merge_only_when_they_are_the_same_client_side_route() -> None:
    def rows(*urls: str) -> tuple[SearchResult, ...]:
        return tuple(SearchResult(title="Rebuild", url=url) for url in urls)

    site = site_filter("rebuild", "example.org")
    base = "https://example.org"
    # A translation of one page is one slot.
    same = rows(f"{base}/docs/app#/north", f"{base}/ja/docs/app#/north", f"{base}/docs/app")
    assert [r.url for r in site_listings("rebuild", same, site)] == [
        f"{base}/docs/app#/north",
        f"{base}/docs/app",
    ]
    # Another route of the script's document is another page, in any language.
    other = rows(f"{base}/docs/app#/north", f"{base}/ja/docs/app#/south")
    assert site_listings("rebuild", other, site) == other
