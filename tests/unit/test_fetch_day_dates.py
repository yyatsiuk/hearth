"""A page's publication and revision dates need evidence independent of a read-day stamp."""

from datetime import UTC, date, datetime

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions, SearchResult
from hearth.output.document import render_header
from hearth.raw_resource import RawResource
from hearth.search.listing_filters import page_window, restrict_time
from hearth.search.snippet_parts import UNDATED
from hearth.temporal import document_dates
from hearth.temporal_projection import with_main_dates

URL = "https://publisher.example/report"
READ = datetime(2026, 4, 10, 0, 2, tzinfo=UTC)
DAY = READ.date()
OLD = "2025-02-03"


def reading(body: str, url: str = URL, **meta: str) -> Document:
    return Document(
        url=url, final_url=url, status="ok", title="Dispatch", markdown=body,
        meta=meta, fetched_at=READ,
    )  # fmt: skip


@pytest.mark.parametrize("mode", ["main", "full"])
@pytest.mark.parametrize(
    "signal",
    [
        '<script type="application/ld+json">{"@type":"WebPage",'
        '"dateModified":"2026-04-10"}</script>',
        '<meta property="article:modified_time" content="2026-04-10T00:00:00Z">',
        '<meta itemprop="dateModified" content="2026-04-10">',
        '<link rel="alternate" type="application/rss+xml" href="/feed">',
    ],
)
def test_read_stamp_never_dates_the_read(mode: Mode, signal: str) -> None:
    html = (
        f"<head><title>Dispatch</title>{signal}</head><body><header>Release archive</header>"
        f"<main><h1>Dispatch</h1><p>{'Older releases are listed below. ' * 40}</p></main></body>"
    )
    headers = {
        "date": "Fri, 10 Apr 2026 00:02:00 GMT",
        "last-modified": "Fri, 10 Apr 2026 00:00:00 GMT",
    }
    snap = layout_free_snapshot(RawResource(URL, URL, 200, headers, html.encode(), READ))
    doc = from_snapshot(snap, ScrapeOptions(mode=mode))
    assert doc.ok
    assert "Updated:" not in render_header(doc)
    (row,), dropped = restrict_time(
        (SearchResult(url=URL, title="Dispatch"),), "week", {URL: doc}, today=DAY
    )
    assert not dropped and row.snippet == "Time window: date not confirmed on the page."


@pytest.mark.parametrize(
    "stamp",
    ["2026-04-10", "2026-04-10T00:00:00", "2026-04-09T05:00:00-07:00", "2026-04-09T23:59:00Z"],
)
def test_unconfirmed_revision_keeps_an_older_publication_in_search(stamp: str) -> None:
    assert not document_dates(reading("Release archive", modified_time=stamp))
    doc = reading(f"Published: {OLD}", modified_time=stamp)
    kept, dropped = restrict_time(
        (SearchResult(url=URL, title="Dispatch"),), "week", {URL: doc}, today=DAY
    )
    assert dropped == 0
    assert kept[0].snippet == "Time window: date not confirmed on the page."
    header = render_header(doc)
    assert f"Published: {OLD}" in header and "Updated:" not in header
    # Once the read day also lies outside the search window, both dates agree.
    assert page_window(doc, date(2026, 5, 1), date(2026, 5, 7)) == ("outside", None)


@pytest.mark.parametrize("start", [date(2026, 4, 3), DAY])
@pytest.mark.parametrize(
    "text",
    [
        "# Dispatch\nUpdated: April 10, 2026",
        "# Dispatch\nApril 10, 2026",
        "# Dispatch\n- **Updated:** April 10, 2026",
    ],
)
def test_visible_current_article_date_confirms(text: str, start: date) -> None:
    doc = reading(text, modified_time="2026-04-10")
    assert [d.label for d in document_dates(doc)] == ["Updated: 2026-04-10"]
    assert page_window(doc, start, DAY)[0] == "inside"


@pytest.mark.parametrize(
    "text",
    [
        "# Dispatch\n## April 10, 2026",
        "# Other story\nApril 10, 2026",
        "# Dispatch\n[Read next](/next)\nApril 10, 2026",
        "# Dispatch\nSource last checked: April 10, 2026",
        "# Dispatch\nApril 8, 2026",
        "# Dispatch\nApril 10, 2026 · Conference Hall",
    ],
)
def test_entry_subject_and_check_dates_cannot_corroborate(text: str) -> None:
    assert page_window(reading(text, modified_time="2026-04-10"), DAY, DAY) == (UNDATED, None)


HOME = "https://publisher.example/"
MENU = "# Directory\n## [Books](/books)\n## Journals\n[Browse](/journals)"


@pytest.mark.parametrize("key", ["published_time", "modified_time"])
def test_navigation_home_cannot_be_dated_by_site_metadata(key: str) -> None:
    doc = reading(MENU, HOME, **{key: OLD})
    assert not document_dates(doc)
    assert page_window(doc, DAY, DAY) == (UNDATED, None)
    assert document_dates(reading(MENU, HOME + "?story=5", **{key: OLD}))
    assert document_dates(reading("# Dispatch\nThe article.", HOME, **{key: OLD}))


def test_root_publication_clock_needs_a_visible_dateline() -> None:
    assert not document_dates(reading("# Welcome", HOME, published_time="2026-04-10T00:02:00"))
    doc = reading("# Dispatch\nPublished: April 10, 2026", HOME, published_time="2026-04-10")
    assert page_window(doc, DAY, DAY)[0] == "inside"


def test_historical_revision_and_article_publication_remain_evidence() -> None:
    assert document_dates(reading("# Dispatch", modified_time="2026-04-09T23:45:00Z"))
    assert document_dates(reading("# Dispatch", modified_time="2026-04"))
    assert document_dates(reading("# Dispatch", published_time="2026-04-10"))


def test_pipe_byline_supports_the_read_day_revision() -> None:
    body = r"April 7, 2026\|Updated April 10, 2026\|5 minutes"
    doc = reading(body, published_time="2026-04-07", modified_time="2026-04-10T00:00:00Z")
    assert [d.label for d in document_dates(doc)] == [
        "Published: 2026-04-07",
        "Updated: 2026-04-10",
    ]


def test_metadata_cannot_complete_a_clipped_byline() -> None:
    body = "# Dispatch\n" + "\n" * (1800 - len("# Dispatch\nApril 10, 2026"))
    assert not document_dates(
        reading(body + "April 10, 2026 event calendar", modified_time="2026-04-10")
    )


def test_article_sections_and_links_do_not_by_themselves_make_a_directory() -> None:
    for body in (
        "# Dispatch\n## References\n[Book](/book)\n[Journal](/journal)",
        "# Dispatch\n## Further reading\n[Learn more](/book)\n[Learn more](/journal)",
        "# Dispatch\n## First\n[More](/about)\n## Second\n[More](/about)",
        "# Dispatch\n## [First](#one)\n## [Second](#two)",
    ):
        assert document_dates(reading(body, HOME, modified_time=OLD))
    assert document_dates(reading(MENU, HOME + "#/article", modified_time=OLD))


def test_feed_entry_and_sitemap_dates_are_not_page_metadata() -> None:
    doc = reading(
        "<feed><entry><updated>2026-04-10</updated></entry></feed>",
        http_last_modified="2026-04-01",
        lastmod="2026-04-10",
        engine_date="2026-04-10",
    )
    assert not document_dates(doc)
    assert page_window(doc, DAY, DAY) == (UNDATED, None)


def test_clock_rule_is_specific_to_html_metadata() -> None:
    doc = reading("Registry record", modified_time="2026-04-10").model_copy(
        update={"content_type": "adapter"}
    )
    assert page_window(doc, DAY, DAY)[0] == "inside"


def test_date_in_a_code_sample_is_not_a_byline() -> None:
    doc = reading("# Dispatch\n    April 10, 2026", modified_time="2026-04-10")
    assert not document_dates(doc)


def test_an_article_can_state_its_revision_beside_the_authors_name() -> None:
    doc = reading("# Dispatch\nApril 10, 2026 · by Staff", modified_time="2026-04-10")
    assert page_window(doc, DAY, DAY)[0] == "inside"


def test_zoneless_clock_may_still_be_the_read_instant_across_midnight() -> None:
    assert not document_dates(reading("Dispatch", modified_time="2026-04-09T17:02:00"))
    assert not document_dates(reading("Dispatch", modified_time="2026-04-09T01:00:00"))


def test_home_menu_can_use_bulleted_links() -> None:
    menu = "## Books\n- [Browse](/books)\n## Journals\n- [Browse](/journals)"
    assert not document_dates(reading(menu, HOME, modified_time=OLD))


def test_articles_at_root_can_link_to_supporting_material_in_different_sections() -> None:
    body = (
        "# Dispatch\n## Methods\nWe measured the river.\n[Data](/data)\n"
        "## Results\nThe level fell.\n[Analysis](/analysis)"
    )
    assert document_dates(reading(body, HOME, modified_time=OLD))


def test_landing_sections_can_explain_each_choice_before_its_action_link() -> None:
    body = (
        "## Hosted\nRun on our servers.\n[Get started](/cloud)\n"
        "## Local\nRun on your machine.\n[Get started](/install)"
    )
    assert not document_dates(reading(body, HOME, modified_time=OLD))


def test_site_clock_above_navigation_is_not_an_article_byline() -> None:
    doc = reading("# Dispatch\nApril 10, 2026\n" + MENU, HOME, modified_time="2026-04-10")
    assert not document_dates(doc)


def test_full_window_uses_the_main_views_modification_witness() -> None:
    main = reading("Published: 2025-02-03", modified_time="2026-04-10")
    full = main.model_copy(update={"markdown": "# Dispatch\nApril 10, 2026\n" + main.markdown})
    assert page_window(main, DAY, DAY) == (UNDATED, None)
    assert page_window(with_main_dates(full, main), DAY, DAY) == (UNDATED, None)


def test_a_fenced_navigation_example_does_not_make_an_article_a_directory() -> None:
    doc = reading("# Dispatch\nA sample menu:\n```md\n" + MENU + "\n```", HOME, modified_time=OLD)
    assert document_dates(doc)


def test_first_archive_entry_cannot_date_the_page() -> None:
    body = "# Dispatch\nApril 10, 2026\n[First item](/first)\nApril 8, 2026\n[Second item](/second)"
    assert not document_dates(reading(body, modified_time="2026-04-10"))


@pytest.mark.parametrize(
    "stamp", ["2026-04-09", "2026-04-09T19:30:00", "2026-04-11", "2026-04-11T23:30:00"]
)
def test_unknown_zone_neighbours_use_the_original_fetch_day(stamp: str) -> None:
    fetched = datetime(2026, 4, 10, 3, tzinfo=UTC)
    doc = reading("Release archive", modified_time=stamp).model_copy(update={"fetched_at": fetched})
    assert not document_dates(doc)
    assert page_window(doc, date(2026, 4, 6), date(2026, 4, 13)) == (UNDATED, None)


@pytest.mark.parametrize("stamp", ["2026-04-08T23:59:59", "2026-04-09T22:00:00Z", "2026-04"])
def test_distant_known_zone_and_imprecise_stamps_remain_evidence(stamp: str) -> None:
    assert document_dates(reading("Article text", modified_time=stamp))


@pytest.mark.parametrize(
    "byline",
    [
        "Updated 10:32 GMT",
        "Last updated 09:15",
        "2 hours ago",
        "35 minutes ago",
        "By Elm Fox\n2 hours ago",
        "By Elm Fox · Updated 10:32 GMT",
        "35 minutes ago · By Elm Fox",
        "April 9, 2026",
        "April 11, 2026",
        "April 9",
    ],
)
def test_article_update_label_backs_the_read_day(byline: str) -> None:
    doc = reading("# Dispatch\n" + byline + "\nArticle text.", modified_time="2026-04-10T00:01:00Z")
    assert [d.label for d in document_dates(doc)] == ["Updated: 2026-04-10"]
    assert page_window(doc, DAY, DAY)[0] == "inside"


@pytest.mark.parametrize(
    "body",
    [
        "# Dispatch\n## Related\nUpdated 10:32 GMT",
        "# Dispatch\n## Comments\n2 hours ago",
        "Last updated 09:15\n# Dispatch\nBody",
        "# Dispatch\nWeather widget · 35 minutes ago",
        "# Dispatch\nText\n---\nUpdated 10:32 GMT",
        "# Dispatch\n```\nUpdated 10:32 GMT\n```",
        "# Dispatch\n    35 minutes ago",
        "# Dispatch\nBy Staff\n    35 minutes ago",
        "# Dispatch\n35 minutes ago · Weather widget",
        "# Dispatch\nUpdated 24:70 GMT",
        "# Dispatch\n120 hours ago",
        "# Dispatch\nUpdated 10:32 GMT from the sample",
        "# Dispatch\n2 hours ago\n[First](/one)\n35 minutes ago\n[Second](/two)",
        "# Dispatch\nApril 2026",
        "# Dispatch\nApril 8",
    ],
)
def test_other_clocks_and_imprecise_bylines_do_not_date_an_article(body: str) -> None:
    doc = reading(body, modified_time="2026-04-01").model_copy(
        update={"fetched_at": datetime(2026, 4, 1, 12, tzinfo=UTC)}
    )
    assert not document_dates(doc)


def test_an_update_clock_cannot_establish_site_publication() -> None:
    assert not document_dates(reading("# Dispatch\n2 hours ago", HOME, published_time="2026-04-10"))


def test_implausible_revision_cannot_contradict_a_confirmed_publication() -> None:
    doc = reading("Published: 2026-04-10", modified_time="2030-01-01")
    assert page_window(doc, DAY, DAY)[0] == "inside"


def test_historical_site_revision_does_not_keep_a_landing_page_in_the_window() -> None:
    doc = reading(f"Published: {OLD}\n" + MENU, HOME, modified_time="2026-03-03")
    assert page_window(doc, date(2026, 3, 1), date(2026, 3, 7)) == ("outside", None)


def test_a_month_precision_stamp_cannot_back_a_specific_day_in_a_paired_byline() -> None:
    doc = reading(
        r"April 7, 2026\|Updated April 10, 2026",
        published_time="2026-04-07",
        modified_time="2026-04",
    )
    assert "Updated: 2026-04-10" not in render_header(doc)


def test_adjacent_day_byline_can_be_later_than_the_stamp() -> None:
    doc = reading("# Dispatch\nApril 10, 2026", modified_time="2026-04-09")
    assert [d.label for d in document_dates(doc)] == ["Updated: 2026-04-09"]
    assert page_window(doc, date(2026, 4, 9), DAY)[0] == "inside"


@pytest.mark.parametrize("line", ["## Comments by Staff", "> Weather team", "    By Staff"])
def test_a_section_or_example_cannot_supply_the_author_line(line: str) -> None:
    doc = reading("# Dispatch\n" + line + "\n35 minutes ago", modified_time="2026-04-10")
    assert not document_dates(doc)


@pytest.mark.parametrize("credit", ["By Elm Fox\n", "Elm Fox · ", ""])
def test_live_dateline_can_follow_the_articles_author_without_a_heading(credit: str) -> None:
    doc = reading(
        credit + "2 hours ago\nArticle text.", author="Elm Fox", modified_time="2026-04-10"
    )
    assert bool(document_dates(doc)) == bool(credit)


def test_prose_that_mentions_a_team_is_not_an_author_credit() -> None:
    body = "# Dispatch\nA forecast from the weather team\n35 minutes ago"
    assert not document_dates(reading(body, modified_time="2026-04-10"))


def test_banner_prose_is_not_an_author_credit() -> None:
    doc = reading("By continuing you accept cookies\n35 minutes ago", modified_time="2026-04-10")
    assert not document_dates(doc)


def test_yearless_dateline_can_cross_new_year_but_a_month_alone_cannot() -> None:
    for byline, expected in [("December 31", True), ("January", False)]:
        doc = reading("# Dispatch\n" + byline, modified_time="2027-01-01").model_copy(
            update={"fetched_at": datetime(2027, 1, 1, 3, tzinfo=UTC)}
        )
        assert bool(document_dates(doc)) == expected


def test_yearless_dates_in_an_archive_cannot_date_the_page() -> None:
    body = "# Dispatch\nApril 9\n[First](/first)\nApril 8\n[Second](/second)"
    assert not document_dates(reading(body, modified_time="2026-04-10"))


def test_a_read_clock_outside_the_window_can_conflict_with_a_visible_update() -> None:
    doc = reading("Updated: 2026-04-07", modified_time="2026-04-10")
    assert page_window(doc, date(2026, 4, 3), date(2026, 4, 9)) == (
        "updated 2026-04-07, modified 2026-04-10",
        None,
    )
