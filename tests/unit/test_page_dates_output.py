"""The document header carries the page's own dates in one short line."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.output import render_document, render_header, render_outline_document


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
