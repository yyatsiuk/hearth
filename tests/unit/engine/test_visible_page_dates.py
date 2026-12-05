"""A detached byline or document-information field dates only its own record."""

from datetime import UTC, datetime

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions
from hearth.raw_resource import RawResource
from hearth.search.listing_filters import page_window
from hearth.temporal import document_dates

URL = "https://publisher.example/2026/07/dispatch"
READ = datetime(2026, 7, 12, tzinfo=UTC)
TITLE = "<h2>Field dispatch</h2>"
BODY = "<p>" + "The team measured daily rainfall at the station. " * 40 + "</p>"
BYLINE = (
    '<div class="post-header"><span itemprop="datePublished">Sunday, July 12, 2026</span></div>'
)


def page(body: str, mode: Mode = "main", head: str = "") -> Document:
    html = (
        '<html lang="en-US"><head><title>Field dispatch |'
        f" Review</title>{head}</head><body>{body}</body></html>"
    )
    snap = layout_free_snapshot(RawResource(URL, URL, 200, {}, html.encode(), READ))
    return from_snapshot(snap, ScrapeOptions(mode=mode))


def labels(doc: Document) -> list[str]:
    return [d.label for d in document_dates(doc)]


@pytest.mark.parametrize("mode", ["main", "full"])
@pytest.mark.parametrize("before", [True, False])
def test_post_header_dates_both_readings(mode: Mode, before: bool) -> None:
    pair = BYLINE + TITLE if before else TITLE + BYLINE
    doc = page(f"<article>{pair}{BODY}</article>", mode)
    assert labels(doc) == ["Published: 2026-07-12"]
    assert page_window(doc, READ.date(), READ.date())[0] == "inside"


@pytest.mark.parametrize(
    ("byline", "day"),
    [
        ('<p class="author">Field team<br>6 June 2025</p>', "2025-06-06"),
        (
            '<div class="article_author"><div>Field team</div><div>June 6, 2025</div></div>',
            "2025-06-06",
        ),
        (
            '<div class="author">Written by <a'
            ' href="/people">Team</a> on 6 June 2025 at 05:22 PM EST.</div>',
            "2025-06-06",
        ),
    ],
)
def test_date_in_title_author_block(byline: str, day: str) -> None:
    assert labels(page(f"<main>{TITLE}{byline}{BODY}</main>")) == [f"Published: {day}"]


@pytest.mark.parametrize(
    ("field", "date"),
    [
        (
            '<div class="article-footer"><p>This page was last modified on <time'
            ' datetime="2025-06-06T16:00:00Z">Jun 6, 2025</time> by the editors.</p></div>',
            "2025-06-06",
        ),
        (
            '<div class="page-metadata"><span>Last updated on <local-time'
            ' datetime="2025-06-07T01:00:00Z">06/06/2025</local-time></span></div>',
            "2025-06-06",
        ),
    ],
)
def test_page_footer_keeps_the_displayed_day(field: str, date: str) -> None:
    assert labels(page(f"<main>{TITLE}{BODY}{field}</main>")) == [f"Updated: {date}"]


def test_publication_month_from_the_named_document_record() -> None:
    record = (
        '<div class="document-information"><dl><dt>RFC:</dt><dd>1234</dd>'
        '<dt>Published:</dt><dd><time datetime="2025-05">May 2025</time></dd></dl></div>'
    )
    html = f"<title>RFC 1234 - Field dispatch</title>{record}<h1>Field dispatch</h1>{BODY}"

    def read(source: str) -> list[str]:
        snap = layout_free_snapshot(RawResource(URL, URL, 200, {}, source.encode(), READ))
        return labels(from_snapshot(snap, ScrapeOptions()))

    assert read(html) == ["Published: 2025-05"]
    assert read(html.replace("<dd>1234", "<dd>4321")) == []


def test_revision_in_a_title_group_corroborates_a_read_day_stamp() -> None:
    field = (
        "<p>Living Standard — Last Updated <time"
        ' class="dt-updated" datetime="2026-07-12">12 July 2026</time></p>'
    )
    stamp = '<meta property="article:modified_time" content="2026-07-12T00:00:00Z">'
    doc = page(f"<hgroup>{TITLE}{field}</hgroup><main>{BODY}</main>", head=stamp)
    assert labels(doc) == ["Updated: 2026-07-12"]
    assert page_window(doc, READ.date(), READ.date())[0] == "inside"
    assert labels(page(f"{TITLE}<main>{BODY}</main>", head=stamp)) == []


@pytest.mark.parametrize(
    "body",
    [
        "<main><h1>Archive</h1><article><h2>Another report</h2>" + BYLINE + "</article></main>",
        "<main>" + TITLE + '<div class="related-posts">' + BYLINE + "</div></main>",
        "<main>" + TITLE + '<section class="comments">' + BYLINE + "</section></main>",
        "<main>" + TITLE + "<aside>" + BYLINE + "</aside></main>",
        "<main>" + TITLE + "<pre>" + BYLINE + "</pre></main>",
        "<main>"
        + TITLE
        + BYLINE.replace('class="post-header"', 'class="post-header" hidden')
        + "</main>",
        "<main>" + TITLE + "<section><h3>Another story</h3>" + BYLINE + "</section></main>",
        "<main>"
        + TITLE
        + '<article><h2><a href="/other">Field dispatch</a></h2>'
        + BYLINE
        + "</article></main>",
        "<main>"
        + TITLE
        + '<div class="author"><time>May 1, 2025</time> or <time>May 2, 2025</time></div></main>',
        "<main>" + TITLE + '<time datetime="2025-06-06">Conference opens</time></main>',
        "<main>"
        + TITLE
        + BODY
        + "</main><footer><p>This page was last modified on <time>June 6, 2025</time></p></footer>",
    ],
)
def test_foreign_or_ambiguous_dates_are_not_page_fields(body: str) -> None:
    assert labels(page(body + BODY)) == []


def test_publisher_masthead_and_story_title_share_the_browser_title() -> None:
    # Both headings occur in the browser title. Only one is the Open Graph title.
    doc = page(
        "<header><h1>Review</h1></header><article>" + TITLE + BYLINE + BODY + "</article>",
        head='<meta property="og:title" content="Field dispatch">',
    )
    assert labels(doc) == ["Published: 2026-07-12"]


@pytest.mark.parametrize("prop", ["dateModified", "datePublished"])
def test_visible_property_supplies_the_kind_even_without_a_label(prop: str) -> None:
    doc = page("<article>" + TITLE + BYLINE.replace("datePublished", prop) + BODY + "</article>")
    kind = "Updated" if prop == "dateModified" else "Published"
    assert labels(doc) == [f"{kind}: 2026-07-12"]


@pytest.mark.parametrize(
    "field",
    [
        '<span itemprop="birthDate">July 12, 2026</span>',
        '<span itemprop="startDate">July 12, 2026</span>',
        "<span>Member since</span><span>July 12, 2026</span>",
    ],
)
def test_other_fields_in_a_post_header_are_not_publication(field: str) -> None:
    assert not labels(
        page(
            "<article>"
            + TITLE
            + '<div class="post-header">'
            + field
            + "</div>"
            + BODY
            + "</article>"
        )
    )


@pytest.mark.parametrize("outer", ["itemscope", 'href="/other"'])
def test_nested_item_and_story_link_cannot_supply_typed_date(outer: str) -> None:
    tag = "a" if outer.startswith("href") else "span"
    nested = f'<{tag} {outer}><span itemprop="datePublished">June 6, 2025</span></{tag}>'
    assert not labels(
        page(
            "<article>"
            + TITLE
            + '<div class="post-header">'
            + nested
            + "</div>"
            + BODY
            + "</article>"
        )
    )


def test_linked_tile_including_its_heading_cannot_date_index() -> None:
    assert not labels(
        page('<main><a href="/another">' + TITLE + BYLINE + "</a>" + BODY + "</main>")
    )


def test_unnamed_related_region_and_document_footer_do_not_share_an_owner() -> None:
    foreign = (
        '<div><h2>Related articles</h2><div class="page-metadata"><p>This page'
        " was last modified on <time>June 6, 2025</time></p></div></div>"
    )
    assert not labels(page("<main>" + TITLE + BODY + foreign + "</main>"))


def test_article_header_time_has_a_visible_local_day() -> None:
    clock = '<time class="published" datetime="2025-06-06T23:00:00Z">June 6, 2025</time>'
    assert labels(
        page("<article><header>" + TITLE + clock + "</header>" + BODY + "</article>")
    ) == ["Published: 2025-06-06"]
    assert not labels(
        page(
            "<article><header>"
            + TITLE
            + clock.replace("June 6, 2025", "Register now")
            + "</header>"
            + BODY
            + "</article>"
        )
    )


def test_local_language_and_machine_clock_constrain_a_numeric_day() -> None:
    field = (
        '<div class="page-metadata"><p>Last updated on <time'
        ' datetime="2025-03-06">06/03/2025</time></p></div>'
    )
    for scoped in (field, field.replace("<p>", '<p lang="en-GB">')):
        assert not labels(page("<main>" + TITLE + BODY + scoped + "</main>"))


def test_an_oversized_numeric_month_day_is_disregarded() -> None:
    field = (
        '<div class="page-metadata"><p>Last updated on <time>May '
        + "9" * 5000
        + ", 2025</time></p></div>"
    )
    assert not labels(page("<main>" + TITLE + BODY + field + "</main>"))


def test_self_linked_title_and_foreign_title_link_are_distinct() -> None:
    def linked(target: str) -> Document:
        return page(
            f'<article><h2><a href="{target}">Field dispatch</a></h2>'
            + BYLINE
            + BODY
            + "</article>"
        )

    assert labels(linked(URL)) == ["Published: 2026-07-12"]
    assert not labels(linked(URL + "?other=1"))


def test_nested_card_clock_in_a_metadata_panel_is_not_a_page_revision() -> None:
    card = (
        "<article><h2>Other story</h2><p>This page was last modified on "
        "<time>June 6, 2025</time></p></article>"
    )
    assert not labels(
        page("<main>" + TITLE + BODY + '<div class="page-metadata">' + card + "</div></main>")
    )


def test_linked_record_binds_its_sibling_date_fields() -> None:
    def record(identifier: str, prefix: str = "Index", key: str = "AB-2025-123") -> list[str]:
        url = "https://records.example/notices/" + key.lower()
        html = (
            f"<title>Index - {key}</title><h1>Notice</h1>"
            + BODY
            + f'<div><strong>Registry entry:</strong><br><a href="/id">{identifier}</a><br>'
            + f"<strong>{prefix} Published Date:</strong><br><span>June 6, 2025</span><br>"
            + f"<strong>{prefix} Last Modified:</strong><br><span>July 7, 2025</span></div>"
        )
        snap = layout_free_snapshot(RawResource(url, url, 200, {}, html.encode(), READ))
        return labels(from_snapshot(snap, ScrapeOptions()))

    assert record("AB-2025-123") == ["Published: 2025-06-06", "Updated: 2025-07-07"]
    assert record("AB-2025-12") == []
    assert record("AB-2025-123", "Another registry") == []
    assert record("123", key="123") == []


@pytest.mark.parametrize(
    "outer",
    ["aside", "pre", "blockquote", 'div class="related-posts"', 'section class="comments"'],
)
def test_even_a_matching_title_inside_foreign_content_is_not_the_page(outer: str) -> None:
    tag = outer.split(maxsplit=1)[0]
    assert not labels(page(f"<{outer}>" + TITLE + BYLINE + f"</{tag}>" + BODY))


def test_two_visible_publication_fields_must_agree() -> None:
    conflict = BYLINE.replace(
        "</span>", '</span><span itemprop="datePublished">June 6, 2025</span>'
    )
    assert not labels(page("<article>" + TITLE + conflict + BODY + "</article>"))


def test_numeric_revision_needs_the_language_of_the_clock() -> None:
    body = (
        "<main>" + TITLE + BODY + '<div class="page-metadata"><p lang="en-GB">Last updated on '
        '<time datetime="2025-06-05">06/05/2025</time></p></div></main>'
    )
    assert not labels(page(body))


def test_a_lone_card_heading_must_name_the_document() -> None:
    assert not labels(page("<article><h2>Another article</h2>" + BYLINE + BODY + "</article>"))


@pytest.mark.parametrize(
    "credit",
    [
        "Member since<br>June 6, 2025",
        '<a href="/other">Another Story</a><a href="/other">June 6, 2025</a>',
        'Written by <a href="/other">on 6 June 2025 at 05:22 PM EST.</a>',
    ],
)
def test_foreign_day_in_a_writer_block_cannot_date_the_story(credit: str) -> None:
    assert not labels(
        page("<article>" + TITLE + '<div class="author">' + credit + "</div>" + BODY + "</article>")
    )


@pytest.mark.parametrize("day", ["June 6, 2035", "June 6, 1985"])
def test_implausible_visible_days_do_not_enter_the_page_metadata(day: str) -> None:
    doc = page(
        "<article>" + TITLE + BYLINE.replace("Sunday, July 12, 2026", day) + BODY + "</article>"
    )
    assert "visible_published" not in doc.meta


def test_unlabelled_day_in_post_metadata_has_no_writer_credit() -> None:
    assert not labels(
        page(
            "<article>"
            + TITLE
            + '<div class="post-meta">Annual Conference<br>March 12, 2024</div>'
            + BODY
            + "</article>"
        )
    )


def test_duplicate_matching_headings_make_the_byline_ambiguous() -> None:
    assert not labels(
        page(
            "<main><article>"
            + TITLE
            + BYLINE
            + BODY
            + "</article><article>"
            + TITLE
            + BODY
            + "</article></main>"
        )
    )
