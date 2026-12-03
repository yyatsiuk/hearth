"""Read the status, request notice and landing address the page actually supplied."""

from datetime import UTC, datetime

import pytest

from hearth.engine import Engine
from hearth.engine.detect.verdict import detect
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_header
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import HOST, OFF, Site, browser_document

ORIGIN = "https://example.org"


def page(
    text: str, status: int = 200, *, title: str = "", path: str = "/read", landing: str = "/read"
) -> Document:
    raw = RawResource(
        ORIGIN + path,
        ORIGIN + landing,
        status,
        {"content-type": "text/html"},
        f"<title>{title}</title><main>{text}</main>".encode(),
        datetime.now(UTC),
    )
    return read_plain(raw, ScrapeOptions())


@pytest.mark.parametrize("status", [400, 402, 405, 415, 418, 451, 500, 503])
def test_short_http_failure_reports_status_and_own_notice(status: int) -> None:
    notice = "This deployment is temporarily paused."
    doc = page(notice, status)
    assert doc.status == "error" and not doc.markdown
    assert doc.block and notice in doc.block.evidence and str(status) in doc.block.evidence


def test_same_notice_in_successful_maintenance_report_is_content() -> None:
    assert page("This deployment is temporarily paused.", 200).ok


def test_error_response_with_long_navigation_and_short_main_is_not_an_article() -> None:
    doc = page(
        "This deployment is temporarily paused.</main><nav>" + "Browse updates " * 230 + "</nav>",
        503,
    )
    assert doc.status == "error"


@pytest.mark.parametrize("status", [200, 400])
def test_parameter_failure_keeps_the_servers_own_words(status: int) -> None:
    doc = page(
        "<h1>Invalid count</h1><p>Received: 5</p><p>Count must be one of: 10, 20, 40.</p>", status
    )
    assert doc.status == "error" and doc.block
    assert "Invalid count Received: 5 Count must be one of: 10, 20, 40." in doc.block.evidence
    assert not doc.markdown


@pytest.mark.parametrize(
    "text",
    [
        "The form marks an invalid count in red.",
        "Invalid count examples are listed below. Count must be one of several supported sizes.",
        "Invalid input is covered in the next lesson.",
        "Example response: Invalid count, Received: 5, Count must be one of: 10, 20.",
    ],
)
def test_short_notes_about_invalid_input_stay_readable(text: str) -> None:
    assert page(text).ok


@pytest.mark.parametrize(
    ("path", "landing", "title", "warn"),
    [
        ("/products/reading-lamp", "/products/", "Products - Store", True),
        ("/en/p/reading-lamp", "/en/category/lighting/", "Products - Store", True),
        ("/articles/weekly-recap", "/articles", "All articles | Journal", True),
        ("/products/reading-lamp", "/products/desk-lamp", "Products - Store", False),
        ("/products/reading-lamp", "/products?sku=203", "Products - Store", False),
        ("/products/reading-lamp", "/products/#/sku/203", "Products - Store", False),
        ("/products/reading-lamp", "/products/", "Reading lamp - Store", False),
        ("/products/", "/products", "Products - Store", False),
        ("/articles/weekly-recap", "/products/", "Products - Store", False),
    ],
)
def test_only_detail_to_listing_redirects_carry_the_warning(
    path: str, landing: str, title: str, warn: bool
) -> None:
    doc = page("Browse the current selection.", path=path, landing=landing, title=title)
    assert doc.ok and "Browse" in doc.markdown
    assert ("redirected to a general page" in render_header(doc).lower()) == warn


@pytest.mark.parametrize("old", ["http_notice", "invalid_request", "catalogue", "article"])
async def test_cache_from_earlier_reader_only_reuses_current_verdicts(
    old: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = HOST + "/products/desk"
    doc = browser_document(url)
    if old == "http_notice":
        doc = doc.model_copy(update={"http_status": 402, "markdown": "Deployment is paused."})
    elif old == "invalid_request":
        doc = doc.model_copy(
            update={"markdown": "# Invalid count\n\nReceived: 5,Count must be one of: 10, 20."}
        )
    elif old == "catalogue":
        doc = doc.model_copy(update={"final_url": HOST + "/products/", "title": "Products - Store"})
    doc = doc.model_copy(
        update={"stats": doc.stats.model_copy(update={"words": len(doc.markdown.split())})}
    )
    site = Site(monkeypatch)
    site.result = doc
    async with Engine(OFF, gate=SchemeGate(), passes=None) as engine:
        await engine.scrape(url, ScrapeOptions())
        site.result = None
        read = await engine.scrape(url, ScrapeOptions())
    assert read.cached == (old == "article")


def test_rendered_notice_without_snapshot_keeps_method_error() -> None:
    url = ORIGIN + "/records"
    verdict = detect(405, {}, url, "", "No such method.", "", rendered=True, requested_url=url)
    assert (
        verdict.status == "error" and verdict.block and "No such method." in verdict.block.evidence
    )
