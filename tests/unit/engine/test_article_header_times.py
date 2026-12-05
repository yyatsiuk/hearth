"""Only a publication or revision field beside the article title dates the page."""

from datetime import UTC, date, datetime

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource
from hearth.search.listing_filters import page_window
from hearth.temporal import document_dates

TITLE = "<h1>Annual Conference</h1>"
CLOCK = '<time {} datetime="2025-06-30">June 30, 2025</time>'
URL = "https://publisher.example/conference"


def article(field: str, *, before: bool = False) -> Document:
    header = field + TITLE if before else TITLE + field
    html = (
        "<title>Annual Conference</title><article><header>"
        + header
        + "</header><p>The program includes talks about seasonal rainfall.</p></article>"
    )
    raw = RawResource(URL, URL, 200, {}, html.encode(), datetime(2025, 7, 1, tzinfo=UTC))
    return from_snapshot(layout_free_snapshot(raw), ScrapeOptions())


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize("attrs", ['class="event-date"', ""])
def test_event_and_unlabelled_times_leave_the_window_unconfirmed(attrs: str, before: bool) -> None:
    doc = article(CLOCK.format(attrs), before=before)
    assert not document_dates(doc)
    assert page_window(doc, date(2025, 6, 25), date(2025, 7, 1))[0] != "inside"


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize(
    ("attrs", "kind"),
    [
        ('itemprop="datePublished"', "published"),
        ('itemprop="dateModified"', "updated"),
        ('property="schema:datePublished"', "published"),
        ('property="https://schema.org/dateModified"', "updated"),
        ('class="dt-published"', "published"),
        ('id="post-date"', "published"),
        ('class="entry-date"', "published"),
        ('id="updated"', "updated"),
        ('class="modified"', "updated"),
    ],
)
def test_header_clock_names_its_own_field(attrs: str, kind: str, before: bool) -> None:
    doc = article(CLOCK.format(attrs), before=before)
    assert doc.meta.get("visible_" + kind) == "2025-06-30"
    assert [d.label for d in document_dates(doc)] == [f"{kind.title()}: 2025-06-30"]


@pytest.mark.parametrize("before", [False, True])
@pytest.mark.parametrize(
    ("label", "kind"),
    [
        ("Published:", "published"),
        ("Posted", "published"),
        ("Updated", "updated"),
        ("Last updated on", "updated"),
        ('By <a href="/writer">Lee Field</a> on', "published"),
    ],
)
def test_visible_clock_label_supplies_its_kind(label: str, kind: str, before: bool) -> None:
    doc = article(f"<p>{label} {CLOCK.format('')}</p>", before=before)
    assert doc.meta.get("visible_" + kind) == "2025-06-30"


@pytest.mark.parametrize("before", [False, True])
def test_label_can_be_a_sibling_of_the_clock_in_the_header(before: bool) -> None:
    doc = article("<span>Last updated:</span>" + CLOCK.format(""), before=before)
    assert doc.meta.get("visible_updated") == "2025-06-30"


@pytest.mark.parametrize(
    ("attrs", "label"),
    [
        ('class="event-date published"', ""),
        ('id="start-date" class="dt-updated"', ""),
        ('class="entry-date" id="endDate"', ""),
        ('class="deadline post-date"', ""),
        ('class="published"', "Schedule:"),
        ('class="updated"', "Opening:"),
        ('itemprop="datePublished"', "Registration:"),
        ('itemprop="dateModified" id="eventDate"', ""),
    ],
)
def test_event_language_overrides_publication_markers(attrs: str, label: str) -> None:
    field = CLOCK.format(attrs)
    doc = article(f'<div class="post-header">{label} {field}</div>')
    assert not document_dates(doc)


def test_known_event_in_a_writer_block_cannot_fall_back_to_the_writer_credit() -> None:
    assert not document_dates(
        article(
            '<div class="author">Field team<br>' + CLOCK.format('class="event-date"') + "</div>"
        )
    )


@pytest.mark.parametrize("label", ["Last updated:", "Updated on"])
def test_label_can_be_inside_the_clock(label: str) -> None:
    field = f'<time datetime="2025-06-30">{label} June 30, 2025</time>'
    doc = article(field)
    assert doc.meta.get("visible_updated") == "2025-06-30"
    assert [d.label for d in document_dates(doc)] == ["Updated: 2025-06-30"]


def test_inside_event_label_overrides_an_article_property() -> None:
    field = (
        '<time itemprop="datePublished" datetime="2025-06-30">Registration: June 30, 2025</time>'
    )
    assert not document_dates(article(field))


def test_unrelated_inline_text_does_not_move_a_clock_beside_the_heading() -> None:
    doc = article("<span>Another story</span>" + CLOCK.format('class="published"'))
    assert not document_dates(doc)


@pytest.mark.parametrize("label", ["Published:", "Updated"])
def test_markdown_cannot_restore_a_date_rejected_by_the_clock(label: str) -> None:
    field = f"<p>{label} " + CLOCK.format('class="event-date"') + "</p>"
    doc = article(field)
    assert not document_dates(doc)
    assert f"{label} June 30, 2025" in doc.markdown


def test_a_separate_publication_field_survives_a_conflicting_event_label() -> None:
    event = "<p>Published: " + CLOCK.format('class="event-date"') + "</p>"
    assert [d.label for d in document_dates(article(event + "<p>Published: June 2, 2025</p>"))] == [
        "Published: 2025-06-02"
    ]


@pytest.mark.parametrize(
    "attribute", ['itemprop="datePublished"', 'property="schema:datePublished"']
)
def test_wrapped_clock_checks_its_own_event_marker_before_using_the_field(attribute: str) -> None:
    for attrs, expected in [("", ["Published: 2025-06-30"]), ('class="event-date"', [])]:
        doc = article(f"<span {attribute}>" + CLOCK.format(attrs) + "</span>")
        assert [d.label for d in document_dates(doc)] == expected
