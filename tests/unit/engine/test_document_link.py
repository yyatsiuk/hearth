"""A short page that offers its document by link says where the document is."""

import pytest

from hearth.engine.extract.document_link import document_link
from hearth.output.document import render_header
from tests.support.shop_page import reading

PAGE = "https://reports.example.org/publications/item/harbour-survey-2026"
FILE = "https://files.example.org/server/bitstreams/4f2a/content"
SUMMARY = (
    "<p>The harbour authority surveyed the bridge approaches in 2025 and again in 2026.</p>"
    "<p>This summary lists the questions the survey answered and who carried it out.</p>"
)


def landing(label: str = "Download (4.9 MB)", href: str = FILE, summary: str = SUMMARY) -> str:
    return (
        "<html><head><title>Harbour survey 2026</title></head><body><main>"
        f"<h1>Harbour survey 2026</h1>{summary}<p><a href='{href}'>{label}</a></p>"
        "</main></body></html>"
    )


def test_a_short_page_with_a_sized_download_names_the_document() -> None:
    doc = reading(landing(), url=PAGE)
    assert doc.ok and "document_link" in doc.diagnostics.warnings
    assert doc.meta["document_link"] == FILE
    header = render_header(doc)
    assert FILE in header and "document itself" in header


@pytest.mark.parametrize("label", ["Report (2 MiB)", "Full text [PDF, 812 KB]", "Звіт (3,1 МБ)"])
def test_other_ways_of_stating_a_files_size(label: str) -> None:
    assert reading(landing(label), url=PAGE).meta.get("document_link") == FILE


@pytest.mark.parametrize(
    "label", ["Download", "Read the full report online", "Version 4 (2026)", "Contact (24 hours)"]
)
def test_a_link_that_does_not_state_a_size_is_no_document_offer(label: str) -> None:
    assert "document_link" not in reading(landing(label), url=PAGE).meta


def test_a_long_page_keeps_its_text_and_says_nothing() -> None:
    long_text = "".join(
        f"<p>Section {i} of the survey describes the bridge approaches in plain words "
        + "and gives the dates of each inspection round. " * 6
        + "</p>"
        for i in range(12)
    )
    assert "document_link" not in reading(landing(summary=long_text), url=PAGE).meta


@pytest.mark.parametrize(
    "href", [PAGE, PAGE + "#files", "mailto:desk@example.org", "/relative.pdf"]
)
def test_the_page_itself_and_non_http_links_are_not_a_document(href: str) -> None:
    assert document_link(f"[Download (4.9 MB)]({href})", PAGE, 40) is None


def test_the_first_sized_link_is_named() -> None:
    markdown = (
        f"Intro\n\n[Download (4.9 MB)]({FILE})\n\n[Annex (1 MB)](https://files.example.org/b)"
    )
    assert document_link(markdown, PAGE, 40) == FILE


def test_an_image_or_a_link_inside_code_is_no_offer() -> None:
    assert document_link(f"![Photo (4.9 MB)]({FILE})", PAGE, 40) is None
    assert document_link(f"`[Download (4.9 MB)]({FILE})`", PAGE, 40) is None
