"""`offset` with `query` reads passages after the offset; a title used twice lists its twins."""

import re

import pytest
from mcp.types import CallToolResult

from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies

URL = "https://example.com/records"
BODY = re.compile(r"--- page content \(untrusted; token=([0-9a-f]{32})\) ---\n(.*?)\n--- end", re.S)


def _records() -> str:
    rows = "\n".join(f"| Town {n} | {n * 7} |" for n in range(1, 60))
    return (
        "# Records\n\n## Early\n\nThe lighthouse keeper recorded wind speeds in 1901.\n\n"
        "## Tables\n\n| Place | Count |\n| --- | --- |\n" + rows + "\n\n"
        "## Late\n\nThe lighthouse keeper recorded tides in 1999.\n"
    )


async def _call(monkeypatch: pytest.MonkeyPatch, text: str, **args: object) -> str:
    async def scrape(request: ScrapeRequest) -> Document:
        return page(request.url, text=text)

    installed_replies(monkeypatch, scrape=scrape)
    result = await mcp_server.server.call_tool("scrape", {"url": URL, **args})
    assert isinstance(result, CallToolResult) and not result.is_error
    return "\n".join(item.text for item in result.content if item.type == "text")


async def test_passages_are_chosen_from_the_text_after_the_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = _records()
    offset = text.index("## Late") - 10

    reply = await _call(monkeypatch, text, query="lighthouse keeper recorded", offset=offset)

    body = BODY.findall(reply)[0][1]
    assert "tides in 1999" in body and "wind speeds" not in body
    assert f"after offset {offset:,}" in reply
    assert "error" not in reply.lower().split("page content")[0]


async def test_an_offset_inside_a_table_keeps_its_header(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _records()
    offset = text.index("| Town 40 |")

    reply = await _call(monkeypatch, text, query="Town 41 count", offset=offset, max_chars=400)

    body = BODY.findall(reply)[0][1]
    assert "| Place | Count |" in body and "| Town 41 | 287 |" in body
    assert "Town 3 |" not in body


async def test_offsets_in_the_reply_count_from_the_start_of_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = _records()
    offset = text.index("## Tables")

    reply = await _call(monkeypatch, text, query="Town 5 count", offset=offset, max_chars=200)

    pointers = [int(n) for n in re.findall(r"offset=(\d+)", reply)]
    assert pointers and all(offset <= n <= len(text) for n in pointers)


async def test_a_title_used_twice_lists_the_other_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "# Records\n\n## Olympic\n\n### Women\n\nFirst Women list.\n\n"
        "## World\n\n### Women\n\nSecond Women list.\n\n## Other\n\n### Women\n\nThird.\n"
    )

    reply = await _call(monkeypatch, text, section="Women")

    assert "First Women list." in reply and "2 other sections share this title" in reply
    assert 'section="5"' in reply and "Records > World > Women" in reply
    assert 'section="7"' in reply

    unique = await _call(monkeypatch, text, section="Olympic")
    assert "share this title" not in unique
