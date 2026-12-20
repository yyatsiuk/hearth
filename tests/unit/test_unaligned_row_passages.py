"""Records of a PDF table whose columns could not be aligned, read with a query.

A PDF reader prints such a table as lines that each end in a Markdown hard break (two spaces),
with the note "Columns could not be aligned." after the printed header rows. A row with no text
prints as a line of only the hard break, which Markdown reads as a blank line.
"""

import pytest
from mcp.types import CallToolResult

from hearth.answers.passages.select import select
from hearth.engine.pdf.table_text import ALIGNMENT_NOTE
from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.output.document import render_document
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies

URL = "https://example.org/quarry.pdf"
HEADER = "Quartz haul by crew  "
NOTE = ALIGNMENT_NOTE + "  "
# A row with no text, as the hard break alone and with other blanks before it.
EMPTY_ROWS = ["  ", "   ", " \t  "]


def _quarry(*lines: str) -> str:
    return (
        "# Quarry log\n\nExtraction notes from the north pit.\n\n"
        + "\n".join(lines)
        + "\n\nClosing remarks about the pit."
    )


def _empty_header_row(blank: str) -> str:
    return _quarry(HEADER, blank, NOTE, "granite 12 41  ", "basalt 7 19")


def _empty_record_row(blank: str) -> str:
    return _quarry(HEADER, NOTE, "granite 12 41  ", blank, "basalt 7 19  ", "marble 3 8")


@pytest.mark.parametrize("blank", EMPTY_ROWS)
def test_an_empty_row_before_the_note_is_not_a_tool_error(blank: str) -> None:
    reply = render_document(page(URL, text=_empty_header_row(blank)), query="basalt haul")
    assert "basalt 7 19" in reply


@pytest.mark.parametrize("blank", EMPTY_ROWS)
def test_a_question_nothing_answers_gets_the_ordinary_reply(blank: str) -> None:
    reply = render_document(page(URL, text=_empty_header_row(blank)), query="zirconium depth")
    assert "Nothing matched the query" in reply


@pytest.mark.parametrize("blank", EMPTY_ROWS)
def test_records_after_an_empty_row_are_still_found(blank: str) -> None:
    result = select(_empty_record_row(blank), "marble", 600)
    assert result.matched and "marble 3 8" in result.text


def test_an_aligned_note_travels_with_the_record_asked_for() -> None:
    result = select(_quarry(HEADER, NOTE, "granite 12 41  ", "basalt 7 19"), "basalt", 600)
    assert result.matched and "basalt 7 19" in result.text
    assert HEADER.strip() in result.text and ALIGNMENT_NOTE in result.text


async def test_scrape_through_the_server_answers_a_query_on_such_a_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scrape(request: ScrapeRequest) -> Document:
        return page(request.url, text=_empty_header_row("  "))

    installed_replies(monkeypatch, scrape=scrape)
    result = await mcp_server.server.call_tool(
        "scrape", {"url": URL, "query": "basalt haul", "max_chars": 800}
    )
    assert isinstance(result, CallToolResult) and not result.is_error
    assert "basalt 7 19" in "\n".join(i.text for i in result.content if i.type == "text")
