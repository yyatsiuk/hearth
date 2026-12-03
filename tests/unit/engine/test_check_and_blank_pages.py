"""A page that is a site's check, or that rendered nothing, is never an `ok` read."""

from datetime import UTC, datetime

import pytest

from hearth.engine.detect.verdict import detect
from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_document

URL = "https://shop.example-forum.com/tea/black/"
ARTICLE = (
    "Shops run a short automatic test before they show a page to an unknown visitor. "
    "This process is automatic and takes a few seconds for most people, and the test "
) * 6


def verdict(title: str, text: str) -> str:
    found = detect(200, {}, URL, title, text, "", rendered=True, content=text)
    return found.block.kind if found.block else found.status


@pytest.mark.parametrize(
    ("title", "text", "expected"),
    [
        pytest.param(
            "Weryfikacja bezpieczeństwa · JDM Shield",
            "Verified All done. This process is automatic and takes a few seconds."
            " Ochrona JDM Shield",
            "waf_generic",
            id="passed-state-english",
        ),
        pytest.param(
            "Weryfikacja bezpieczeństwa · JDM Shield",
            "Weryfikacja bezpieczeństwa Sprawdzamy Twoje połączenie… "
            "Ten proces jest automatyczny i trwa kilka sekund.",
            "waf_generic",
            id="running-state-polish",
        ),
        pytest.param(
            "Security check · Example Shield",
            "Security check Checking your connection… This process is automatic.",
            "waf_generic",
            id="running-state-english",
        ),
        pytest.param("Security check · Example Docs", ARTICLE, "ok", id="article-on-checks"),
        pytest.param(
            "Security checklist · Example Docs",
            "This process is automatic.",
            "ok",
            id="other-title",
        ),
        pytest.param(
            "Weryfikacja bezpieczeństwa · Blog",
            "Jak działa weryfikacja dwuetapowa w banku i dlaczego warto ją włączyć.",
            "ok",
            id="title-without-check-text",
        ),
    ],
)
def test_a_thin_page_titled_and_worded_as_a_check_is_that_check(
    title: str, text: str, expected: str
) -> None:
    assert verdict(title, text) == expected


def read(body: str, options: ScrapeOptions | None = None, title: str = "") -> Document:
    markup = f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>"
    raw = RawResource(URL, URL, 200, {}, markup.encode(), datetime.now(UTC))
    return from_snapshot(layout_free_snapshot(raw), options or ScrapeOptions())


def test_a_page_that_rendered_no_text_is_an_error_with_a_next_step() -> None:
    document = read("<script>window.ready = true;</script><div style='display:none'>Hi</div>")
    assert document.status == "error" and document.block is not None
    assert document.block.kind == "not_rendered"
    assert "rendered no text" in document.block.evidence
    assert document.block.suggestion.startswith("Retry once later")


@pytest.mark.parametrize(
    ("body", "options", "title"),
    [
        pytest.param(
            '<img src="/photo.jpg">', ScrapeOptions(include_images=True), "", id="asked-images"
        ),
        pytest.param("<div></div>", ScrapeOptions(screenshots=True), "", id="asked-screenshots"),
        pytest.param("<main><p>Closed today.</p></main>", None, "Hours", id="a-few-words"),
        pytest.param("<main><p>営業中</p></main>", None, "", id="a-few-characters"),
    ],
)
def test_a_page_with_anything_the_caller_asked_for_stays_ok(
    body: str, options: ScrapeOptions | None, title: str
) -> None:
    document = read(body, options, title)
    assert document.status == "ok"


def test_an_image_the_caller_did_not_ask_for_is_not_text() -> None:
    assert read('<img src="/photo.jpg">').status == "error"


def test_requested_image_links_do_not_add_words_to_an_empty_text_reading() -> None:
    doc = read('<img src="/photo.jpg">', ScrapeOptions(include_images=True))
    reply = render_document(doc, query="photo")
    assert doc.ok and doc.stats.words == 0
    assert "Showing the whole document (0 words)" in reply and "the text read (0 words)" in reply
    assert "![](https://shop.example-forum.com/photo.jpg)" in reply
