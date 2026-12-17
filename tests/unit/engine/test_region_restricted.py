"""A page the site redirects to when it refuses the reader's region is reported as that."""

from datetime import UTC, datetime

import pytest

from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource

ASKED = "https://example.com/"


def read(final: str, body: str, title: str = "Example") -> Document:
    html = f"<html><head><title>{title}</title></head><body>{body}</body></html>"
    raw = RawResource(
        ASKED, final, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    return read_plain(raw, ScrapeOptions())


@pytest.mark.parametrize(
    "final",
    [
        "https://www.example.com/security/example-region-ban?source=1",
        "https://example.com/geo-blocked",
        "https://example.com/errors/not-available-in-your-region",
    ],
)
def test_a_redirect_to_a_region_restriction_page_is_blocked(final: str) -> None:
    doc = read(
        final, "<main><p>This service is restricted in your region. Please sign in.</p></main>"
    )
    assert doc.status == "blocked", doc.markdown
    assert doc.block is not None and doc.block.kind == "region_restricted"
    assert "region" in doc.block.evidence


def test_a_long_page_on_a_region_path_and_a_page_asked_for_directly_stay_ok() -> None:
    prose = "<p>" + "The ferry timetable changes with the tide and the season. " * 40 + "</p>"
    article = read(
        "https://example.com/news/region-ban-explained", f"<main><h1>News</h1>{prose}</main>"
    )
    assert article.ok
    raw = RawResource(
        "https://example.com/geo-blocked",
        "https://example.com/geo-blocked",
        200,
        {"content-type": "text/html"},
        b"<html><head><title>Geo-blocking</title></head><body><main><p>Notes on geo-blocking "
        b"for site owners: the rule has a short list of exceptions and costs.</p>"
        b"</main></body></html>",
        datetime.now(UTC),
    )
    assert read_plain(raw, ScrapeOptions()).ok
