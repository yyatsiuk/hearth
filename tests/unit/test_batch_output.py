"""A batch_scrape reply holds at most 60,000 characters and says how many pages it shortened."""

import re
from datetime import UTC, datetime

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.batch_output import BATCH_CHARS
from hearth.document_output import aggregate_document
from hearth.models import BlockInfo, Document
from hearth.output import render_batch
from hearth.passage_history import History
from tests.support.reply_service import installed_replies

_TOKEN = re.compile(r"token=[0-9a-f]{32}")


def page(n: int, text: str) -> Document:
    return Document(
        url=f"https://docs.example-forum.com/guide/{n}",
        final_url=f"https://docs.example-forum.com/guide/{n}",
        status="ok",
        title=f"Guide part {n}",
        markdown=text,
        fetched_at=datetime(2026, 11, 30, tzinfo=UTC),
    )


def long_text(n: int, size: int = 8000) -> str:
    sentence = f"Part {n}: the relay drains its queue before the standby is promoted. "
    return (sentence * (size // len(sentence) + 1))[:size]


def test_a_batch_that_fits_prints_what_it_printed_before() -> None:
    docs = [
        page(1, "The relay keeps a change log."),
        page(2, long_text(2, 3000)),
        Document(
            url="https://docs.example-forum.com/gone",
            final_url="https://docs.example-forum.com/gone",
            status="not_found",
            http_status=404,
            block=BlockInfo(kind="http_404", evidence="HTTP 404", suggestion="Check the URL."),
            fetched_at=datetime(2026, 11, 30, tzinfo=UTC),
        ),
    ]
    seen: History = {}
    before = "\n\n".join(
        f"## {i}\n" + aggregate_document(doc, 8000, None, seen) for i, doc in enumerate(docs, 1)
    )
    assert _TOKEN.sub("token", render_batch(docs, 8000)) == _TOKEN.sub("token", before)


def test_fifty_pages_of_eight_thousand_characters_share_the_bound() -> None:
    docs = [page(n, long_text(n)) for n in range(1, 51)]
    reply = render_batch(docs, 8000)
    assert len(reply) <= BATCH_CHARS
    assert reply.splitlines()[0] == (
        "Shortened to fit 60,000 characters: 50 of 50 pages. "
        "Pass out_dir (CLI: -o) to write every page whole."
    )
    for n in range(1, 51):
        part = reply.split(f"## {n}\n", 1)[1].split("\n\n## ", 1)[0]
        assert "Status: ok" in part and f"Part {n}: the relay" in part
        assert "Continue with offset=" in part

    # Short pages keep all of their text; the long ones share what they leave.
    mixed = [page(n, f"Part {n} is short.") if n <= 10 else docs[n - 1] for n in range(1, 51)]
    reply = render_batch(mixed, 8000)
    assert len(reply) <= BATCH_CHARS and "40 of 50 pages" in reply.splitlines()[0]
    assert all(f"Part {n} is short." in reply for n in range(1, 11))
    longest = max(len(part) for part in reply.split("\n\n## ")[11:])
    assert longest > BATCH_CHARS // 50  # they got the short pages' unused share


async def test_max_chars_each_has_an_upper_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)  # No fixture operation can perform a read.
    arguments = {"urls": ["https://example-forum.com/"], "max_chars_each": 30_001}
    try:
        result = await mcp_server.server.call_tool("batch_scrape", arguments)
    except Exception as exc:
        result = str(exc)
    text = (
        "\n".join(item.text for item in result.content if item.type == "text")
        if isinstance(result, CallToolResult)
        else result
    )
    assert "30000" in text.replace(",", "") and "max_chars_each" in text
