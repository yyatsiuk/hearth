"""The document header carries the page's own dates in one short line."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.output.render import render_document, render_header, render_outline_document


def document(**meta: str) -> Document:
    return Document(
        url="https://example.com/post",
        final_url="https://example.com/post",
        status="ok",
        title="Post",
        markdown="# Post\n\nText.",
        meta=meta,
        fetched_at=datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )


def dates_lines(header: str) -> list[str]:
    return [line for line in header.splitlines() if "Published:" in line or "Updated:" in line]


@pytest.mark.parametrize(
    ("meta", "line"),
    [
        (
            {"published_time": "2024-05-01T08:00:00+00:00", "modified_time": "2026-11-02"},
            "Published: 2024-05-01 · Updated: 2026-11-02",
        ),
        ({"published_time": "2014"}, "Published: 2014"),
        (
            {"published_time": "2016-03-12T09:01:23+00:00", "modified_time": "2016-03-12"},
            "Published: 2016-03-12",
        ),
        ({"modified_time": "2026-10-31T17:51:07+09:00"}, "Updated: 2026-10-31"),
    ],
)
def test_one_line_with_the_days_known(meta: dict[str, str], line: str) -> None:
    assert dates_lines(render_header(document(**meta))) == [line]


def test_no_line_without_a_page_date() -> None:
    header = render_header(document(http_last_modified="2026-10-26T15:01:55+00:00"))
    assert dates_lines(header) == []
    assert "2026-10-26" not in header


def test_the_line_sits_in_every_rendering_above_the_content() -> None:
    doc = document(published_time="2024-05-01")
    for rendered in (render_document(doc), render_outline_document(doc)):
        assert rendered.index("Published: 2024-05-01") < rendered.index("# Post")


def test_a_document_cached_before_normalisation_shows_only_a_valid_day() -> None:
    assert dates_lines(render_header(document(published_time="2026-03-27T23:45:25.281Z"))) == [
        "Published: 2026-03-27"
    ]
    assert dates_lines(render_header(document(published_time="May 1, 2024"))) == []
    assert dates_lines(render_header(document(published_time="1970-01-01T00:00:00Z"))) == []


def test_a_failed_read_has_no_dates_line() -> None:
    failed = document(published_time="2024-05-01").model_copy(update={"status": "not_found"})
    assert dates_lines(render_header(failed)) == []


def test_printed_effective_range_is_visible_even_when_passages_skip_it() -> None:
    doc = document().model_copy(
        update={
            "content_type": "pdf",
            "markdown": (
                "<!-- page 1 -->\n\n# Weekday timetable\n\n"
                + "| Train 105 | 08:00a |\n" * 220
                + "\n## EFFECTIVE April 17\u201321 & April 24\u201328, 2023"
                "\n\n<!-- page 2 -->\n\nAnother timetable."
            ),
        }
    )
    assert "Effective: 2023-04-17 to 2023-04-28" in render_header(doc)
    assert "Period ended before 2026" in render_document(doc, query="2026 train 105 timetable")


def test_effective_start_alone_does_not_imply_expiry() -> None:
    doc = document().model_copy(
        update={"markdown": "# Weekday timetable\n\nEffective January 31, 2025\n\nTrain 105."}
    )
    header = render_document(doc, query="current train 105 timetable")
    assert "Effective: 2025-01-31" in header
    assert "Period ended" not in header


def test_cached_read_opens_with_its_age() -> None:
    doc = document().model_copy(update={"cached": True})
    header = render_document(doc, query="flight status today")
    assert header.splitlines()[0].startswith("Cached · ")
    assert "old" in header.splitlines()[0]
    assert header.count("cached,") == 0


def test_the_page_own_updated_and_reviewed_lines_win_over_metadata() -> None:
    # cdc.gov, 2026-11-26: the header said "Published: 2026-05-12" from metadata while the
    # page's footer says "Published: July 17, 2024", "Updated: August 18, 2025".
    footer = (
        "About this page\n\nPublished: July 17, 2024\n\nUpdated: August 18, 2025\n\n"
        "This page was last updated on this date.\n\nReviewed: August 18, 2025"
    )
    body = "# Preventing spread\n\n" + "Stay home when sick. " * 200 + "\n\n" + footer
    doc = document(published_time="2026-05-12T11:14:22+00:00", modified_time="2026-05-12")
    header = render_header(doc.model_copy(update={"markdown": body}))
    assert dates_lines(header) == ["Published: 2024-07-17 · Updated: 2025-08-18"]


def test_a_date_heading_wins_over_a_distant_metadata_date() -> None:
    # ecb.europa.eu reference rates, 2026-11-26: an evidence line said 2026-03-23 from
    # metadata while the page's heading said "26 November 2026".
    body = "# Euro foreign exchange reference rates\n\n## 26 November 2026\n\n| USD | 1.0975 |"
    fetched = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)
    doc = document(published_time="2026-03-23")
    doc = doc.model_copy(update={"markdown": body, "fetched_at": fetched})
    assert dates_lines(render_header(doc)) == ["Published: 2026-03-23 · Updated: 2026-11-26"]


def test_a_cached_reading_says_its_age_where_the_reply_says_what_it_shows() -> None:
    # uscis.gov G-1055, 2026-11-26: a PDF read from a cache 43 hours old hid a row a fresh
    # read showed, and the question asked for the fees "currently in effect".
    old = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    doc = document().model_copy(update={"cached": True, "fetched_at": old})
    reply = render_document(doc, query="current fee")
    first = reply.splitlines()[0]
    assert first.startswith("Cached · ") and "fresh=true" in first
    passages = next(
        line for line in reply.splitlines() if line.startswith("Showing the whole document")
    )
    assert "from a copy read" in passages


@pytest.mark.parametrize(
    "text",
    [
        "Released on 2026-01-16.",
        "See [the schedule](https://example.org/2026-11-17/plan).",
        "Invalid: 2026-02-31.",
    ],
)
def test_same_invalid_and_link_dates_leave_metadata_header_alone(text: str) -> None:
    doc = document(modified_time="2026-01-16").model_copy(update={"markdown": text})
    assert dates_lines(render_header(doc)) == ["Updated: 2026-01-16"]


@pytest.mark.parametrize(
    ("text", "show_updated"),
    [
        ("Released on 2026-11-17.", False),
        ("Support ends 2027-10-31.", True),
        ("Support ends November 2026.", True),  # The day within this month is unknown.
        ("Released in October 2026.", False),
        ("Support ends 2027-10-31. Released on 2026-11-17.", False),
        ("Released on 2026-11-18.", False),  # The day of the reading counts.
    ],
)
def test_only_dates_through_the_read_day_contradict_the_metadata(
    text: str, show_updated: bool
) -> None:
    doc = document(modified_time="2026-01-16").model_copy(update={"markdown": text})
    assert dates_lines(render_header(doc)) == (["Updated: 2026-01-16"] if show_updated else [])
