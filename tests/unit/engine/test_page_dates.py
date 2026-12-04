"""When a page says it was published and changed: sources, their order and the checks."""

import json
from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.extract.page_dates import PageDates, page_dates
from hearth.engine.http_first.extract import layout_free_snapshot, read_plain
from hearth.engine.snapshot.page import Node
from hearth.models import ScrapeOptions
from hearth.text.dates import parse_when, plausible

URL = "https://example-forum.com/2024/05/failover"
READ_AT = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
PROSE = "".join(
    f"<p>Step {i}. The operator drains the queue, checks the replica lag and only then "
    "promotes the standby, writing each decision into the change log.</p>"
    for i in range(6)
)


def ld(*items: object) -> str:
    return "".join(
        f'<script type="application/ld+json">{json.dumps(item)}</script>' for item in items
    )


def raw(head: str = "", body: str = "", headers: dict[str, str] | None = None) -> RawResource:
    html = f"<!doctype html><html><head><title>Failover</title>{head}</head><body>{body}</body>"
    return RawResource(
        URL,
        URL,
        200,
        {"content-type": "text/html; charset=utf-8", **(headers or {})},
        (html + "</html>").encode(),
        READ_AT,
    )


def dates(head: str = "", body: str = "", headers: dict[str, str] | None = None) -> PageDates:
    page = raw(head, body, headers)
    return page_dates(layout_free_snapshot(page).root, page.headers, READ_AT, (URL,))


def found(result: PageDates) -> dict[str, str]:
    return result.meta()


# Parsing


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("2024-05-01", "2024-05-01"),
        ("2026-11-02T14:30:00Z", "2026-11-02T14:30:00+00:00"),
        ("2007-10-02T15:10:17.00Z", "2007-10-02T15:10:17+00:00"),
        ("2017-02-22T00:00-08:00", "2017-02-22T00:00:00-08:00"),
        ("2026-10-31T17:51:07+0900", "2026-10-31T17:51:07+09:00"),
        ("2026-11-17 15:25:03 UTC", "2026-11-17T15:25:03+00:00"),
        ("2026-08-16 13:47:16 +0500 +0500", "2026-08-16T13:47:16+05:00"),  # Hugo
        ("2026-11-12T14:05:59.542114", "2026-11-12T14:05:59"),  # no zone stays without one
        ("2017/04/04", "2017-04-04"),  # citation_publication_date
        ("2015/05", "2015-05"),
        ("2014", "2014"),
        ("2016 Jun 3", "2016-06-03"),  # PubMed
        ("Tue, 08 Sep 2026 15:17:08 GMT", "2026-09-08T15:17:08+00:00"),
        ("Wed Jul 11 2018 04:30:17 GMT-0400 (Eastern Daylight Time)", "2018-07-11T04:30:17-04:00"),
    ],
)
def test_accepted_formats_are_normalised_at_their_own_precision(value: str, text: str) -> None:
    when = parse_when(value)
    assert when is not None and when.text == text


@pytest.mark.parametrize(
    "value",
    ["May 1, 2024", "yesterday", "2026-13-01", "2026-02-30", "2026-11-02T25:00:00Z",
     "2026-11-02T10:00:00+25:00", "2016 Mayday 3", "", "2026-11-02 and more"],
)  # fmt: skip
def test_anything_else_is_no_date(value: str) -> None:
    assert parse_when(value) is None


def test_a_time_without_a_zone_may_mean_any_zone() -> None:
    local = parse_when("2026-11-02T10:00:00")
    utc = parse_when("2026-11-02T10:00:00Z")
    tokyo = parse_when("2026-11-02T10:00:00+09:00")
    assert local and utc and tokyo
    assert local.overlaps(utc) and local.overlaps(tokyo) and not utc.overlaps(tokyo)


def test_placeholders_and_future_dates_are_implausible() -> None:
    for value, ok in [
        ("1989-12-31", False),
        ("1990-01-01", True),
        ("1970-01-01T00:00:00Z", False),
        ("2026-11-19T11:00:00Z", True),  # less than a day ahead: a clock or zone
        ("2026-11-20T13:00:00Z", False),
    ]:
        when = parse_when(value)
        assert when is not None and plausible(when, READ_AT) is ok, value


# Each source alone


def test_json_ld_states_both_dates() -> None:
    head = ld(
        {
            "@context": "https://schema.org",
            "@type": "BlogPosting",
            "datePublished": "2024-05-01T08:00:00Z",
            "dateModified": "2026-11-02T14:30:00+01:00",
        }
    )
    assert found(dates(head)) == {
        "published_time": "2024-05-01T08:00:00+00:00",
        "modified_time": "2026-11-02T14:30:00+01:00",
    }


def test_date_created_stands_in_for_a_missing_publication_date() -> None:
    head = ld({"@type": "Article", "dateCreated": "2024-05-01"})
    assert found(dates(head)) == {"published_time": "2024-05-01"}


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("article:published_time", "published_time"),
        ("citation_publication_date", "published_time"),
        ("dc.date.issued", "published_time"),
        ("DC.date", "published_time"),
        ("parsely-pub-date", "published_time"),
        ("date", "published_time"),
        ("article:modified_time", "modified_time"),
        ("og:updated_time", "modified_time"),
        ("dcterms.modified", "modified_time"),
    ],
)
def test_each_meta_tag_alone(name: str, key: str) -> None:
    attr = "property" if ":" in name else "name"
    assert found(dates(f'<meta {attr}="{name}" content="2024-05-01">')) == {key: "2024-05-01"}


def test_time_elements_count_only_when_marked_as_the_page_date() -> None:
    marked = '<time itemprop="datePublished" datetime="2024-05-01">May 1</time>'
    pubdate = '<time pubdate datetime="2024-05-02T09:00:00">May 2</time>'
    unmarked = '<time datetime="2025-01-01">New year</time>'
    assert found(dates(body=marked + unmarked)) == {"published_time": "2024-05-01"}
    assert found(dates(body=pubdate + unmarked)) == {"published_time": "2024-05-02T09:00:00"}
    assert found(dates(body=unmarked + PROSE)) == {}


def test_last_modified_is_reported_apart_and_only_when_a_day_old() -> None:
    old = {"last-modified": "Mon, 26 Oct 2026 15:01:55 GMT"}
    fresh = {"last-modified": "Wed, 18 Nov 2026 06:00:00 GMT"}  # six hours before the read
    assert found(dates(headers=old)) == {"http_last_modified": "2026-10-26T15:01:55+00:00"}
    assert found(dates(headers=fresh)) == {}
    stated = '<meta property="article:modified_time" content="2026-11-01">'
    assert found(dates(stated, headers=old)) == {"modified_time": "2026-11-01"}


# Order of trust and disagreement


def test_json_ld_beats_meta_tags_beats_microdata() -> None:
    meta = (
        '<meta property="article:published_time" content="2026-03-27T23:45:25.281Z">'
        '<meta property="article:modified_time" content="2026-03-28">'
    )
    micro = '<time itemprop="datePublished" datetime="2020-01-01">Jan 1</time>'
    item = {"@type": "SocialMediaPosting", "datePublished": "2019-04-16T22:01:01Z"}
    result = dates(ld(item) + meta, micro)
    assert (result.published_from, result.modified_from) == (
        "json-ld",
        "meta article:modified_time",
    )
    assert found(result) == {
        "published_time": "2019-04-16T22:01:01+00:00",
        "modified_time": "2026-03-28",
    }
    assert dates(meta, micro).published_from == "meta article:published_time"
    assert found(dates(body=micro)) == {"published_time": "2020-01-01"}


def test_graph_and_list_valued_json_ld_find_the_article() -> None:
    graph = {
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "WebSite", "datePublished": "2001-01-01"},
            [{"@type": ["Article", "TechArticle"], "datePublished": "2024-05-01"}],
            {"@type": "WebPage", "dateModified": "2026-11-02"},
        ],
    }
    listed = [
        {"@type": "BreadcrumbList"},
        {"@type": "schema:NewsArticle", "datePublished": "2024-05-01"},
    ]
    nested = {
        "@type": "WebPage",
        "mainEntity": {"@type": "ScholarlyArticle", "datePublished": "2015-05-27"},
    }
    assert found(dates(ld(graph))) == {
        "published_time": "2024-05-01",
        "modified_time": "2026-11-02",
    }
    assert found(dates(ld(listed))) == {"published_time": "2024-05-01"}
    assert found(dates(ld(nested))) == {"published_time": "2015-05-27"}


def test_the_item_naming_this_page_wins_over_related_stories() -> None:
    related = {
        "@type": "NewsArticle",
        "url": "https://example-forum.com/other",
        "datePublished": "2019-01-01",
    }
    own = {"@type": "NewsArticle", "@id": URL + "#article", "datePublished": "2024-05-01"}
    assert found(dates(ld(related, own))) == {"published_time": "2024-05-01"}


def test_disagreeing_items_are_no_date_and_the_next_source_decides() -> None:
    first = {"@type": "BlogPosting", "datePublished": "2019-01-01"}
    second = {"@type": "BlogPosting", "datePublished": "2024-05-01"}
    meta = '<meta property="article:published_time" content="2023-02-03">'
    assert found(dates(ld(first, second))) == {}
    assert found(dates(ld(first, second) + meta)) == {"published_time": "2023-02-03"}


def test_dates_of_other_items_and_of_listings_are_not_the_page_date() -> None:
    comment = (
        '<div itemscope itemtype="https://schema.org/Comment">'
        '<time itemprop="datePublished" datetime="2026-01-01">Jan</time></div>'
    )
    listing = "".join(
        f'<div itemscope itemtype="https://schema.org/Question">'
        f'<meta itemprop="dateCreated" content="2026-11-1{i} 10:00:00Z"></div>'
        for i in range(3)
    )
    assert found(dates(body=comment + PROSE)) == {}
    assert found(dates(body=listing + PROSE)) == {}


def test_malformed_json_ld_is_ignored() -> None:
    broken = '<script type="application/ld+json">{"@type": "Article", "datePublished": </script>'
    meta = '<meta name="citation_publication_date" content="2016 Jun 3">'
    assert found(dates(broken + meta)) == {"published_time": "2016-06-03"}


def test_a_change_before_the_publication_is_dropped() -> None:
    item = {"@type": "Article", "datePublished": "2024-05-01", "dateModified": "2023-01-01"}
    assert found(dates(ld(item))) == {"published_time": "2024-05-01"}
    same_day = {
        "@type": "Article",
        "datePublished": "2024-05-01T10:00:00Z",
        "dateModified": "2024-05-01",
    }
    assert set(found(dates(ld(same_day)))) == {"published_time", "modified_time"}


def test_an_implausible_value_falls_through_to_the_next_source() -> None:
    item = {"@type": "Article", "datePublished": "0001-01-01T00:00:00Z"}
    meta = '<meta property="article:published_time" content="2024-05-01">'
    assert found(dates(ld(item) + meta)) == {"published_time": "2024-05-01"}


def test_an_embedded_document_states_its_own_dates() -> None:
    frame = Node(
        "#document",
        frame_url="https://ads.example-forum.com/",
        children=(Node("meta", {"property": "article:published_time", "content": "2026-01-01"}),),
    )
    root = Node("html", children=(Node("body", children=(Node("iframe", children=(frame,)),)),))
    assert page_dates(root, {}, READ_AT).meta() == {}


# The browser-free path


def test_the_plain_http_reading_carries_the_dates_in_meta() -> None:
    head = ld({"@type": "BlogPosting", "datePublished": "2024-05-01"}) + (
        '<meta property="article:published_time" content="2023-01-01">'
    )
    document = read_plain(
        raw(
            head,
            f"<main><h1>Failover</h1>{PROSE}</main>",
            {"last-modified": "Mon, 26 Oct 2026 15:01:55 GMT"},
        ),
        ScrapeOptions(),
    )
    assert document.ok
    assert document.meta["published_time"] == "2024-05-01"
    assert document.meta["http_last_modified"] == "2026-10-26T15:01:55+00:00"
    assert "modified_time" not in document.meta


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("og:article:published_time", "published_time"),
        ("og:article:modified_time", "modified_time"),
        ("ms.date", "modified_time"),
    ],
)
def test_article_and_document_head_dates(name: str, key: str) -> None:
    tag = f'<meta name="{name}" content="2024-05-01">'
    assert found(dates(tag)) == {key: "2024-05-01"}


@pytest.mark.parametrize(
    "name", ["ms.date", "og:article:published_time", "og:article:modified_time"]
)
def test_related_card_meta_does_not_date_page(name: str) -> None:
    assert found(dates(body=f'<article><meta name="{name}" content="2024-05-01"></article>')) == {}


def test_disagreeing_document_meta_has_no_single_date() -> None:
    head = "".join(f'<meta name="ms.date" content="2024-05-0{i}">' for i in (1, 2))
    assert found(dates(head)) == {}


@pytest.mark.parametrize("identity", [{}, {"url": URL}, {"@id": URL + "#course"}])
def test_main_course_states_its_publication_and_revision(identity: dict[str, str]) -> None:
    course = {"@type": "Course", "datePublished": "2024-05-01", "dateModified": "2024-05-15"}
    assert found(dates(ld(course | identity))) == {
        "published_time": "2024-05-01",
        "modified_time": "2024-05-15",
    }


@pytest.mark.parametrize(
    "item",
    [
        {"@type": "SoftwareApplication"},
        {"@type": "Product"},
        {"@type": "Course", "url": URL + "/other"},
    ],
)
def test_described_item_does_not_date_page(item: dict[str, str]) -> None:
    assert found(dates(ld(item | {"datePublished": "2024-05-01"}))) == {}


def test_catalog_course_without_page_identity_does_not_date_the_catalog() -> None:
    course = {"@type": "Course", "datePublished": "2024-05-01"}
    assert found(dates(ld({"@graph": [{"@type": "CollectionPage"}, course]}))) == {}


@pytest.mark.parametrize(
    "course",
    [
        {"@type": "Course", "@id": URL + "#card", "url": URL + "/course"},
        {"@type": "Course", "url": URL + "#course-a"},
        {"@type": "Course", "url": URL + "#course-a", "@id": URL + "/course"},
        {"@type": ["Product", "Course"], "url": URL},
        {"@type": ["Course", "SoftwareApplication"], "url": URL},
    ],
)
def test_course_card_cannot_publish_its_catalog(course: dict[str, object]) -> None:
    graph = [{"@type": "CollectionPage", "url": URL}, course | {"datePublished": "2024-05-01"}]
    assert not found(dates(ld({"@graph": graph})))


def test_fragment_only_course_in_catalog_and_creation_date_are_not_publication() -> None:
    course = {"@type": "Course", "datePublished": "2024-05-01", "@id": URL + "#course-card"}
    assert not found(dates(ld({"@graph": [{"@type": "CollectionPage", "url": URL}, course]})))
    assert not found(dates(ld({"@type": "Course", "dateCreated": "2024-05-01"})))
