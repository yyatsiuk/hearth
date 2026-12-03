"""A partial PDF says, above its content, which pages were read and how to read on."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth.cache.store import SQLiteCache, document_key
from hearth.daemon.schemas import ScrapeRequest
from hearth.mcp import server as mcp_server
from hearth.models import Diagnostics, Document, ScrapeOptions
from hearth.output.render import render_document, render_outline_document
from hearth.reading.focus import focused
from tests.support.reply_service import installed_replies


def partial(*warnings: str, first: int = 1, last: int = 300, total: int = 2727) -> Document:
    return Document(
        url="https://example.com/manual.pdf",
        final_url="https://example.com/manual.pdf",
        status="ok",
        content_type="pdf",
        tier="direct",
        markdown=f"<!-- page {first} -->\n\n# Intro\n\nText.",
        meta={"pdf_pages": str(total), "pdf_first_page": str(first), "pdf_last_page": str(last)},
        diagnostics=Diagnostics(warnings=("pdf_partial", *warnings)),
        fetched_at=datetime(2026, 11, 17, tzinfo=UTC),
    )


def _head(rendered: str) -> str:
    return rendered.split("--- page content", maxsplit=1)[0]


def test_page_cap_statement_names_the_range_and_the_next_page() -> None:
    head = _head(render_document(partial()))
    assert "Warnings: pdf_partial" in head
    assert (
        "Partial PDF: only pages 1-300 of 2,727 were read; hearth reads at most 300 pages "
        "per request. Continue with first_page=301." in head
    )


def test_time_limit_statement_says_why_it_stopped() -> None:
    head = _head(render_document(partial("pdf_time_limit", last=143, total=475)))
    assert (
        "Partial PDF: only pages 1-143 of 475 were read; parsing stopped at the time limit. "
        "Continue with first_page=144." in head
    )


def test_last_window_has_no_continuation() -> None:
    head = _head(render_document(partial(first=301, last=307, total=307)))
    assert "Partial PDF: only pages 301-307 of 307 were read (from first_page=301)." in head
    assert "Continue" not in head


def test_outline_carries_the_statement_too() -> None:
    assert "Partial PDF: only pages 1-300 of 2,727" in render_outline_document(partial())


async def test_time_limited_read_is_not_cached_but_a_page_window_is(tmp_path: Path) -> None:
    now = datetime(2026, 11, 17, 1, tzinfo=UTC).timestamp()
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now)
    options = ScrapeOptions()
    stopped = partial("pdf_time_limit")
    await cache.put(stopped.url, options, stopped)
    assert await cache.get(stopped.url, options) is None
    window = partial()
    await cache.put(window.url, options, window)
    assert await cache.get(window.url, options) is not None


def test_a_search_stopped_by_time_says_which_pages_it_searched() -> None:
    searched = partial("pdf_time_limit", last=412, total=480)
    searched = searched.model_copy(update={"meta": {**searched.meta, "pdf_search": "true"}})
    assert (
        "Partial PDF: only pages 1-412 of 480 were searched for the query; parsing stopped at "
        "the time limit. Continue with first_page=413." in _head(render_document(searched))
    )


async def test_a_query_never_reuses_a_cached_page_window(tmp_path: Path) -> None:
    now = datetime(2026, 11, 17, 1, tzinfo=UTC).timestamp()
    cache = SQLiteCache(tmp_path / "cache.db", clock=lambda: now)
    options = ScrapeOptions()
    window = partial()
    await cache.put(window.url, options, window)
    with focused("cooling tower", 1000):
        assert await cache.get(window.url, options) is None
    whole = window.model_copy(
        update={"meta": {"pdf_search": "true"}, "diagnostics": Diagnostics(), "markdown": "All."}
    )
    await cache.put(whole.url, options, whole)
    with focused("cooling tower", 1000):
        assert (found := await cache.get(whole.url, options)) and found.markdown == "All."
    # A read without a query still gets its own window.
    assert (found := await cache.get(window.url, options)) and found.meta == window.meta


def test_first_page_is_part_of_the_cache_key_only_when_set() -> None:
    url = "https://example.com/manual.pdf"
    assert document_key(url, ScrapeOptions(first_page=1)) == document_key(url, ScrapeOptions())
    assert document_key(url, ScrapeOptions(first_page=301)) != document_key(url, ScrapeOptions())


async def test_mcp_scrape_and_outline_pass_first_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[int] = []

    async def scrape(request: ScrapeRequest) -> Document:
        seen.append(request.options.first_page)
        return partial(first=301, last=600)

    installed_replies(monkeypatch, scrape=scrape)
    monkeypatch.chdir(tmp_path)
    for tool in ("scrape", "outline"):
        result = await mcp_server.server.call_tool(
            tool, {"url": "https://example.com/manual.pdf", "first_page": 301}
        )
        assert isinstance(result, CallToolResult) and not result.is_error
        text = "\n".join(item.text for item in result.content if item.type == "text")
        assert "only pages 301-600 of 2,727 were read" in text
        assert (
            f'Next pages: {tool} {{"url": "https://example.com/manual.pdf", "first_page": 601}}'
            in text
        )
    assert seen == [301, 301]
    # The tool's input schema refuses a page before the first.
    with pytest.raises(Exception, match="first_page"):
        await mcp_server.server.call_tool(
            "scrape", {"url": "https://example.com/manual.pdf", "first_page": 0}
        )
