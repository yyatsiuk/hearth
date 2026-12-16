"""Inline replies stay small and say what they are."""

import tempfile
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth.mcp import server as mcp_server
from hearth.models import CrawlPage, CrawlResult, DocStats, SearchResponse, SearchResult
from hearth.output.render import render_crawl, render_document, render_search
from tests.support.fake_engine import page
from tests.support.platform import ABSOLUTE_CWD
from tests.support.reply_service import installed_replies

OUT_DIR = Path(ABSOLUTE_CWD, "out")


def _crawl(count: int) -> CrawlResult:
    pages = tuple(
        CrawlPage(
            url=f"https://docs.example.org/p{i}",
            status="not_found" if i == 70 else "ok",
            title=f"Page {i}",
            words=100,
            file=f"{i:03d}-p{i}.md",
        )
        for i in range(1, count + 1)
    )
    return CrawlResult(
        job_id="j1", done=True, root="https://docs.example.org/", out_dir=str(OUT_DIR), pages=pages
    )


def test_a_long_crawl_index_is_summarised_inline_and_points_to_the_file() -> None:
    whole = render_crawl(_crawl(84))
    assert whole.count("https://docs.example.org/p") == 84
    short = render_crawl(_crawl(84), inline=30)
    assert short.count("https://docs.example.org/p") == 30
    assert "83 ok, 1 not_found" in short
    # The page that failed is listed even though it sits past the first 30.
    assert "https://docs.example.org/p70 " in short
    assert f"54 more pages are listed in {OUT_DIR / 'index.md'}" in short
    assert render_crawl(_crawl(5), inline=30).count("https://docs.example.org/p") == 5


def test_a_batch_index_is_not_called_a_crawl() -> None:
    text = render_crawl(_crawl(3), kind="batch")
    assert "batch index" in text and "crawl index" not in text
    assert text.startswith("Batch: done · 3 pages")


def test_an_adapter_read_names_its_source_once() -> None:
    doc = page("https://news.ycombinator.com/item?id=1").model_copy(
        update={"content_type": "adapter", "tier": "adapter"}
    )
    text = render_document(doc)
    assert "site API via adapter" in text and "adapter via adapter" not in text


def _response() -> SearchResponse:
    doc = page("https://example.com/a", text=" ".join(f"word w{i}" for i in range(2000)))
    doc = doc.model_copy(update={"stats": DocStats(words=4000)})
    result = SearchResult(title="A", url="https://example.com/a", document=doc)
    # The query matches the page: an unmatched query gets a short page map instead.
    return SearchResponse(query="word", results=(result,))


def test_search_page_reads_honour_a_per_page_cap() -> None:
    assert len(render_search(_response(), 1000)) < 2500
    assert len(render_search(_response())) > 6000


async def test_mcp_search_passes_the_per_page_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    async def search(request: object) -> SearchResponse:
        return _response()

    installed_replies(monkeypatch, search=search)
    monkeypatch.chdir(Path(tempfile.gettempdir()))
    result = await mcp_server.server.call_tool(
        "search", {"query": "q", "scrape_top": 1, "max_chars_each": 1000}
    )
    assert isinstance(result, CallToolResult) and not result.is_error
    text = "\n".join(item.text for item in result.content if item.type == "text")
    assert len(text) < 2500 and "showing about 222 of 4,000 words" in text
