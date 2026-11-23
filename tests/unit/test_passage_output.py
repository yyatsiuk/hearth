"""Caller-visible passage budgets, provenance, scoping and legacy output."""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.daemon.schemas import ScrapeRequest
from hearth.models import Document, SearchResponse, SearchResult
from hearth.output import render_batch, render_batch_search, render_document, render_search
from tests.support.fake_engine import page

URL = "https://example.com/guide"
BODY = re.compile(
    r"--- page content \(untrusted; token=([0-9a-f]{32})\) ---\n(.*?)\n"
    r"--- end of page content \(token=\1\) ---",
    re.S,
)


def test_shared_passage_is_shown_once_in_each_kind_of_reply() -> None:
    shared = "Cache entries expire after one day."
    a = page(URL, text=shared)
    b = page(URL + "/other", text=f"# Other\n\n{shared}\n\nCache writes are atomic.")
    results = tuple(SearchResult(title="Guide", url=d.url, document=d) for d in (a, b))
    search = SearchResponse(query="cache", results=results)
    batch_search = tuple(
        SearchResponse(query=q, results=(r,))
        for q, r in zip(("expire", "cache"), results, strict=True)
    )
    for text in (
        render_batch((a, b), query="cache"),
        render_search(search),
        render_batch_search(batch_search),
    ):
        bodies = [body for _, body in BODY.findall(text)]
        assert len(bodies) == 2 and bodies[0] == shared
        assert "Cache writes are atomic." in bodies[1] and text.count(shared) == 1
        assert "Repeated passages already shown in: " + URL in text
        assert "showing 6 of 12 words" in text
    # The first passage alone fills the budget. The second page can spend it on new evidence.
    short = render_batch((a, b), len(shared), query="cache")
    assert BODY.findall(short)[1][1].endswith("Cache writes are atomic.")

    # A query-free continuation can be the only shared passage in two long pages.
    tail = "\n\n## Appendix\n\n" + "Spare parts are listed here. " * 12
    note = "Allow it to cool completely before restoring power."
    a = page(URL, text=f"The relay opens when the motor overheats.\n\n{note}{tail}")
    b = page(URL + "/other", text=f"A second relay protects the main supply.\n\n{note}{tail}")
    text = render_batch((a, b), 160, query="relay")
    assert note in BODY.findall(text)[0][1] and text.count(note) == 1
    assert "Repeated passages already shown in: " + URL in text


def test_batch_header_cap_keeps_delimiters_and_attributions_complete() -> None:
    shared = "The worker replies immediately."
    doc = page(URL, text=f"```\n{'abcdefg' * 900}\n```\n\n{shared}")
    skipped = SearchResult(title="t" * 10_000, url=URL, document=doc)
    visible = SearchResult(title="Worker", url=URL, document=doc)
    responses = tuple(
        SearchResponse(query="worker", results=(skipped if i == 0 else visible,)) for i in range(10)
    )
    text = render_batch_search(responses)
    assert len(text) <= 60_000 and text.count("Engine health:") == 10
    assert text.count(shared) == 1 and len(BODY.findall(text)) == 10
    assert "(truncated)" in text and text.count("Repeated passages already shown in:") == 9


async def test_query_is_client_only_section_relative_and_refused_with_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = "Archive answer first."
    body = (
        f"# Old\n\n## Notes\n\n{other}\n\n### Table\n\nAn older schedule.\n\n"
        "# Live\n\n## Notes\n\nAnswer: two days.\n\n"
        "### Table\n\n| Answer | Clock |\n|---|---|\n" + "| tomorrow | noon |\n" * 15
    )
    calls = []

    class Client:
        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def scrape(self, request: ScrapeRequest) -> Document:
            calls.append(request)
            assert request.section is None
            assert (
                "query" not in request.model_dump() and "query" not in request.options.model_dump()
            )
            return page(request.url, text=body)

    monkeypatch.setattr(mcp_server, "ServiceClient", Client)
    args = {"url": URL, "query": "answer", "section": "Live", "max_chars": 90}
    for payload in (args, dict(args, offset=0)):
        result = await mcp_server.server.call_tool("scrape", payload)
        assert isinstance(result, CallToolResult) and not result.is_error
        text = "\n".join(item.text for item in result.content if item.type == "text")
        if "offset" in payload:
            assert "offset and query cannot be used together" in text
        else:
            assert "Answer: two days." in BODY.findall(text)[0][1] and other not in text
            assert 'section="Live > Notes > Table"' in text and "save_to" in text
    assert len(calls) == 1


def test_no_query_keeps_the_sequential_reply_and_save_receipt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    doc = Document(
        url=URL,
        final_url=URL,
        status="ok",
        markdown="alpha beta",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    monkeypatch.setattr("secrets.token_hex", lambda size: "a" * (size * 2))
    token = "a" * 32
    head = f"URL: {URL}\nNetwork route: direct\nStatus: ok · html via browser · 0 words"
    head += " · fetched 2026-01-01 00:00 UTC"
    expected = (
        head
        + "\nShowing characters 0-6 of 10. Continue with offset=6.\n\n"
        + f"--- page content (untrusted; token={token}) ---\nalpha \n"
        + f"--- end of page content (token={token}) ---\n\n"
        + "TRUNCATED at 6 of 10 characters. Call scrape again with offset=6, "
        + "or pass save_to to write the whole document to a file."
    )
    assert render_document(doc, 6) == expected
    assert render_batch((doc, doc), 6) == f"## 1\n{expected}\n\n## 2\n{expected}"
    saved = doc.model_copy(update={"saved_path": str(tmp_path / "page.md")})
    assert render_document(saved, query="beta") == render_document(saved)
    miss = render_document(doc, 6, query="rainbow")
    assert "Nothing matched" in miss and BODY.findall(miss)[0][1] == "alpha "


def test_query_lists_the_omitted_rows_and_the_existing_continuation() -> None:
    doc = page(
        URL,
        text="""# Service prices

| Service | Price |
| --- | --- |
| Replacement | $45 |
| Renewal | $21 |
| Duplicate | $18 |
""",
    )
    reply = render_document(doc, 110, query="What is the renewal price?")
    excerpt = BODY.findall(reply)[0][1]
    assert "Service | Price" in excerpt and "Renewal | $21" in excerpt
    assert len(excerpt) <= 110
    assert "2 table rows omitted. Use save_to without section" in reply
