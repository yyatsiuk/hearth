"""An outline's suggested next read must work on the document it describes."""

from pathlib import Path

import pytest

from hearth.models import BlockInfo
from hearth.output import render_document, render_outline_document, save_document
from hearth.read_timing import ReadTiming, timeout_step
from hearth.sections import section_document
from tests.support.fake_engine import page


def test_headingless_read_points_only_to_reading_text() -> None:
    doc = page("https://example.org/report", text="An unstructured report.\n" * 90)
    text = render_outline_document(doc)
    assert "0 sections" in text and "no headings" in text
    assert "offset" in text and "query" in text
    assert "Read one" not in text and 'section="' not in text
    assert "No section matches '3'" in render_outline_document(doc, section="3")


def test_later_pdf_window_keeps_the_first_headings_and_the_window_in_its_hints() -> None:
    parts = ["### Prior finding", "### Previous item"] + [
        f"## Part {i}\n" + "\n".join(f"### Entry {j}" for j in range(10)) for i in range(10)
    ]
    doc = page("https://example.org/report.pdf", text="\n".join(parts)).model_copy(
        update={"content_type": "pdf", "meta": {"pdf_first_page": "301"}}
    )
    text = render_outline_document(doc)
    assert "1      ### Prior finding" in text and "2      ### Previous item" in text
    hints = [line for line in text.splitlines() if "Read one" in line or "call outline" in line]
    assert len(hints) == 2
    for line in hints:
        assert "first_page=301" in line and "--first-page 301" in line
    assert section_document(doc, "1")[0].markdown.strip() == parts[0]
    ordinary = render_outline_document(page(doc.url, text="\n".join(parts)))
    assert "first_page" not in ordinary and "### Prior finding" not in ordinary


def test_outline_timeout_names_the_command_that_accepts_the_longer_deadline() -> None:
    suggestion = timeout_step(None, remembered=True)
    doc = page("https://example.org/manual").model_copy(
        update={
            "status": "error",
            "block": BlockInfo(kind="timeout", evidence="Read timed out", suggestion=suggestion),
        }
    )
    text = render_outline_document(doc)
    assert "scrape(url, timeout_s=120)" in text and "hearth scrape URL --timeout 120" in text
    assert "two minutes" in text and suggestion in render_document(doc)
    for seen in ("no_response", "no_text", None):
        timing = ReadTiming()
        timing.seen = seen
        block = BlockInfo(
            kind="timeout", evidence="Timed out", suggestion=timeout_step(timing, remembered=True)
        )
        receipt = render_outline_document(doc.model_copy(update={"block": block}))
        assert "outline(url, fresh=true)" in receipt and "hearth outline URL --fresh" in receipt
        assert ("timeout_s" in receipt) == (seen != "no_response")
    other = BlockInfo(kind="timeout", evidence="Queue full", suggestion="Wait for the host.")
    assert "timeout_s" not in render_outline_document(doc.model_copy(update={"block": other}))


@pytest.mark.parametrize("final", ["report.PDF?lang=en", "landing.html"])
def test_pdf_address_that_returns_html_names_the_observed_url(final: str, tmp_path: Path) -> None:
    doc = page("https://example.org/report.PDF?lang=en", text="# Landing page").model_copy(
        update={"final_url": f"https://example.org/{final}"}
    )
    for rendered in (render_outline_document(doc), render_document(doc)):
        assert f"Final URL: {doc.final_url}" in rendered
        assert "HTML page" in rendered
    path = tmp_path / "report.md"
    save_document(doc, path, (tmp_path,))
    saved = path.read_text()
    assert f'final_url: "{doc.final_url}"' in saved and 'content_type: "html"' in saved
    pdf = doc.model_copy(update={"content_type": "pdf"})
    assert "Final URL:" not in render_outline_document(pdf)
    html = page("https://example.org/view?ref=report.pdf")
    assert "Final URL:" not in render_outline_document(html)
    copy = doc.model_copy(update={"meta": {"read_instead": "https://example.org/archive"}})
    assert "Final URL:" not in render_outline_document(copy)
    assert "Final URL:" not in render_outline_document(doc.model_copy(update={"tier": "fallback"}))
