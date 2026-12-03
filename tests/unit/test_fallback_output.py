"""Provider attribution and cache lifetime stay correct on all output paths."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.answers.evidence.compose import render
from hearth.cache.store import SQLiteCache
from hearth.config import CacheSettings
from hearth.models import Diagnostics, Document, ScrapeOptions, SearchResponse, SearchResult
from hearth.output.render import render_document
from hearth.shopping import mark_remote_shopping


def recovered(**changes: object) -> Document:
    return Document.model_validate(
        {
            "url": "https://example-forum.com/article",
            "final_url": "https://example-forum.com/article",
            "status": "ok",
            "tier": "fallback",
            "meta": {"provider": "firecrawl", "credits_used": "2"},
            "markdown": "# Recovered content\n\nPublic article.",
            "fetched_at": datetime.fromtimestamp(1000, UTC),
        }
        | changes
    )


def test_fallback_header_attributes_provider_and_credits_without_trusting_browser_meta() -> None:
    assert "via firecrawl (fallback, 2 credits)" in render_document(recovered())
    assert "via firecrawl" not in render_document(recovered(tier="browser"))
    assert "via firecrawl" not in render_document(recovered(tier="cache", cached=True))


@pytest.mark.parametrize("kind", ["html", "pdf", "text", "json", "xml"])
async def test_fallback_cache_never_outlives_browser_and_retains_attribution(
    tmp_path: Path, kind: str
) -> None:
    now = [1000.0]
    cache = SQLiteCache(
        tmp_path / "cache.db", CacheSettings(ttl_html_s=10, ttl_file_s=100), clock=lambda: now[0]
    )
    document = recovered(content_type=kind)
    options = ScrapeOptions(fallback=True)
    await cache.put(document.url, options, document)
    hit = await cache.get(document.url, options)
    assert hit is not None and hit.tier == "fallback" and hit.cached
    assert "via firecrawl (fallback, 2 credits)" in render_document(hit)
    assert await cache.get(document.url, ScrapeOptions(fallback=False)) is None
    now[0] += 10
    assert await cache.get(document.url, options) is None


@pytest.mark.parametrize("source", ["fallback", "archive", "proxy"])
def test_remote_shop_facts_carry_source_and_stated_location_in_header_and_body(source: str) -> None:
    url = "https://www.walmart.com/ip/123"
    meta = (
        {"archived_at": "2020-01-01", "read_instead": "https://example.org/copy"}
        if source == "archive"
        else {}
    )
    doc = recovered(
        url=url,
        final_url=url,
        tier="fallback" if source == "fallback" else "browser",
        diagnostics=Diagnostics(egress="relay" if source == "proxy" else "direct"),
        meta=meta,
        markdown="Ships toTest City, 00000\n\nPickup today. $12.",
    )
    marked = mark_remote_shopping(doc)
    assert marked.markdown.startswith("Prices, stock, pickup and delivery")
    assert "Page location: Ships toTest City, 00000" in marked.markdown
    assert mark_remote_shopping(marked) == marked
    rendered = render_document(marked, offset=10)
    assert "Page location: Ships toTest City, 00000" in rendered.split("Status: ok")[0]
    if source == "fallback":
        assert "Read instead: Firecrawl" in rendered


def test_archive_capture_time_in_scrape_and_evidence_headings() -> None:
    doc = recovered(
        tier="browser",
        meta={
            "archived_at": "2026-11-30",
            "read_instead": "https://web.archive.org/web/20261130152048/https://example.org/board",
        },
        diagnostics=Diagnostics(warnings=("archived_copy", "connected_check_fallback_met_check")),
    )
    header = render_document(doc)
    status = next(line for line in header.splitlines() if line.startswith("Status:"))
    assert "archived copy of 2026-11-30 15:20 UTC" in status
    assert "connected browser also met a visitor check or a refusal" in header
    result = SearchResponse(query="board", results=(SearchResult(title="Board", url=doc.url),))
    heading = next(
        line for line in render(result, [doc], "board", 4000).splitlines() if line.startswith("[1]")
    )
    assert "archived copy of 2026-11-30 15:20 UTC" in heading
    listed = SearchResponse(
        query="board",
        results=(
            SearchResult(title="Board", url=doc.meta["read_instead"], snippet="Board update"),
        ),
    )
    snippet = render(listed, [], "board", 4000)
    assert "archived copy of 2026-11-30 15:20 UTC · snippet only" in snippet
    live = recovered(meta={}, tier="browser")
    assert "archived copy" not in render_document(live) and "fetched 1970-01-01" in render_document(
        live
    )
