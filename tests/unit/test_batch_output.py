"""A batch_scrape reply holds at most 60,000 characters and says how many pages it shortened."""

import re
from datetime import UTC, datetime

import pytest
from mcp.types import CallToolResult

from hearth.answers.passages.history import History
from hearth.mcp import server as mcp_server
from hearth.models import BlockInfo, Document
from hearth.output.batch import BATCH_CHARS
from hearth.output.document import aggregate_document
from hearth.output.render import render_batch
from hearth.tools.caller import Surface, replying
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
        'Call save(urls, path="pages") to write every page whole.'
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


def sections(reply: str) -> list[str]:
    return re.split(r"\n\n(?=## \d+\n)", reply)[1:]


def reference_page(n: int, seed: int) -> Document:
    """A long reference page: paragraphs of 80 to 1,480 characters, as a library page has."""
    paragraphs: list[str] = []
    while sum(map(len, paragraphs)) < 40_000:
        seed = (seed * 1103515245 + 12345) % 2**31
        paragraphs.append(" ".join(f"w{n}x{i}" for i in range((80 + seed % 1400) // 6)))
    return page(n, "\n\n".join(paragraphs))


def test_every_page_cut_at_its_paragraphs_still_gets_its_share_of_text() -> None:
    # Text is cut at paragraph ends, so a page's length moves in steps as its limit falls.
    # Shrinking the limit by the overshoot stalled on such steps: twelve docs.python.org
    # pages came back with three holding no text and 16,000 characters unused (2026-11-30).
    docs = [reference_page(n, 700 + n) for n in range(1, 13)]
    reply = render_batch(docs, 8000)
    assert 58_000 < len(reply) <= BATCH_CHARS
    assert reply.splitlines()[0].startswith("Shortened to fit 60,000 characters: 12 of 12 pages.")
    for n, part in enumerate(sections(reply), 1):
        assert f"w{n}x0" in part and "Continue with offset=" in part, part[:300]


@pytest.mark.parametrize("source", ["cli", "mcp"])
def test_pages_with_no_room_for_text_come_last_and_say_their_text_was_left_out(
    source: Surface,
) -> None:
    # 100 pages of 30,000 characters: an equal share (about 600) holds no text after the
    # page's own lines, so the first pages take the least text while the rest keep room for
    # their status lines.
    docs = [page(n, long_text(n, 30_000)) for n in range(1, 101)]
    with replying(source, "batch_scrape"):
        reply = render_batch(docs, 30_000)
    assert len(reply) <= BATCH_CHARS
    assert "100 of 100 pages" in reply.splitlines()[0]
    parts = sections(reply)
    read = [n for n, part in enumerate(parts, 1) if "--- page content (" in part]
    # With a route line on every page, 74 pages held 14,329 source characters.
    assert read == list(range(1, 78))
    quoted = re.findall(
        r"--- page content \(untrusted; token=(\w+)\) ---\n(.*?)"
        r"\n--- end of page content \(token=\1\) ---",
        reply,
        re.S,
    )
    assert sum(len(body) for _, body in quoted) == 14_911
    for part in parts[len(read) :]:
        assert "URL: " in part and "Status: ok" in part
        step = "Run hearth scrape URL." if source == "cli" else "Scrape this URL to read it."
        assert part.endswith(f"Its text was left out to fit this reply. {step}")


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
