"""An outline's suggested next read must work on the document it describes."""

from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth.mcp import server as mcp_server
from hearth.models import BlockInfo, Document
from hearth.output.render import render_document, render_outline_document, save_document
from hearth.output.sections import section_document
from hearth.reading.timing import ReadTiming, timeout_step
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies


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
        assert "first_page=301" in line and "--first-page" not in line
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
    assert "allow more time with timeout_s" in text and "--timeout" not in text
    assert (
        "two minutes" in text
        and "allow more time with timeout_s, up to 120 s" in render_document(doc)
    )
    for seen in ("no_response", "no_text", None):
        timing = ReadTiming()
        timing.seen = seen
        block = BlockInfo(
            kind="timeout", evidence="Timed out", suggestion=timeout_step(timing, remembered=True)
        )
        receipt = render_outline_document(doc.model_copy(update={"block": block}))
        assert "fresh=true asks again" in receipt and "--fresh" not in receipt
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
    saved = path.read_text(encoding="utf-8")
    assert f'final_url: "{doc.final_url}"' in saved and 'content_type: "html"' in saved
    pdf = doc.model_copy(update={"content_type": "pdf"})
    assert "Final URL:" not in render_outline_document(pdf)
    html = page("https://example.org/view?ref=report.pdf")
    assert "Final URL:" not in render_outline_document(html)
    copy = doc.model_copy(update={"meta": {"read_instead": "https://example.org/archive"}})
    assert "Final URL:" not in render_outline_document(copy)
    assert "Final URL:" not in render_outline_document(doc.model_copy(update={"tier": "fallback"}))


def test_cached_outline_and_scrape_share_the_age_and_original_fetch_time() -> None:
    doc = page("https://example.org/notes", text="# Example").model_copy(update={"cached": True})
    outline = render_outline_document(doc).splitlines()
    scrape = render_document(doc).splitlines()
    assert outline[0] == scrape[0] and outline[0].startswith("Cached · ")
    assert next(x for x in outline if x.startswith("Status:")) in scrape


def test_whole_page_has_no_save_hint_and_an_older_metadata_update_is_dropped() -> None:
    doc = page("https://example.org/news", text="Latest release: 2025-11-25.").model_copy(
        update={"meta": {"modified_time": "2025-01-16"}}
    )
    reply = render_document(doc, query="latest release")
    assert "write the whole page" not in reply
    assert "Updated: 2025-01-16" not in reply


def test_shortened_heading_map_can_have_the_same_word_count_as_the_page() -> None:
    text = "# Alpha\n\nReference " + "Q" * 115 + "\n\n# Beta\n\nComplete."
    doc = page("https://example.org/notes", text=text)
    reply = render_document(doc, 134, query="absentunseen")
    assert "Reference …" in reply and "write the whole page" in reply


async def test_installed_outline_accepts_the_scrape_deadline_and_old_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float | None] = []

    async def scrape(request: ScrapeRequest) -> Document:
        seen.append(request.options.timeout_s)
        return page(request.url, text="# An example")

    installed_replies(monkeypatch, scrape=scrape)
    url = "https://example.org/manual.pdf"
    for args in ({"url": url}, {"url": url, "timeout_s": 90}):
        result = await mcp_server.server.call_tool("outline", args)
        assert isinstance(result, CallToolResult) and not result.is_error
        assert any("An example" in item.text for item in result.content if item.type == "text")
    assert seen == [None, 90]
    for invalid in (0, 121):
        with pytest.raises(Exception, match="timeout_s"):
            await mcp_server.server.call_tool("outline", {"url": url, "timeout_s": invalid})
