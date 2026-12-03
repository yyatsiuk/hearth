"""A query can search past a window using the same PDF download, in either read order."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import CacheSettings
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.engine.pdf.reader import PDF_PAGE_CAP
from hearth.models import Document, ScrapeOptions
from hearth.reading.focus import PDF_SEARCH, focused
from tests.support.engine_defaults import SchemeGate
from tests.support.pdf_builder import PdfBuilder


@pytest.mark.parametrize("query_first", [True, False])
async def test_window_and_extended_query_share_the_download(
    tmp_path: Path, query_first: bool
) -> None:
    url = "https://example.org/manual.pdf"
    pdf = PdfBuilder()
    for n in range(PDF_PAGE_CAP + 1):
        pdf.page().text(72, 72, f"Sentence from page {n + 1}.")
    body = pdf.build()
    downloads = []

    def download(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == url
        downloads.append(url)
        return httpx.Response(200, content=body, headers={"content-type": "application/pdf"})

    cache = SQLiteCache(tmp_path / "cache.db")
    if query_first:
        # The same address previously returned a 404 under the ordinary window key.
        gone = Document(
            url=url,
            final_url=url,
            status="not_found",
            http_status=404,
            fetched_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        await cache.put(url, ScrapeOptions(), gone)
    async with Engine(cache=cache, gate=SchemeGate()) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(download))
        for i, query in enumerate((query_first, not query_first, query_first)):
            with focused("sentence" if query else None, 1000):
                result = await engine.scrape(url, ScrapeOptions(fresh=query_first and i == 0))
            assert result.ok and result.cached == (i > 0)
            assert result.stats.pages == PDF_PAGE_CAP + int(query)
            assert (f"Sentence from page {PDF_PAGE_CAP + 1}." in result.markdown) == query
            assert len(downloads) == 1
        await engine.scrape(url, ScrapeOptions(fresh=True))
        assert len(downloads) == 2


async def test_derived_window_expires_with_its_source_and_a_404_replaces_both(
    tmp_path: Path,
) -> None:
    url = "https://example.org/manual.pdf"
    now = datetime.now(UTC).timestamp()
    cache = SQLiteCache(tmp_path / "cache.db", CacheSettings(ttl_file_s=10), clock=lambda: now)
    pdf = PdfBuilder()
    pdf.page().text(72, 72, "One page.")
    saved = Document(
        url=url,
        final_url=url,
        status="ok",
        content_type="pdf",
        tier="direct",
        meta={PDF_SEARCH: "true"},
        fetched_at=datetime.fromtimestamp(now, UTC),
    )
    opts = ScrapeOptions(fallback=False)
    await cache.put(url, opts, saved, source=pdf.build())
    reader = SQLiteCache(
        cache.path, CacheSettings(ttl_file_s=100, ttl_not_found_s=1), clock=lambda: now
    )
    assert (await reader.get(url, opts)).ok
    now += 11
    assert await reader.get(url, opts) is None
    now -= 10
    gone = saved.model_copy(
        update={
            "meta": {},
            "status": "not_found",
            "http_status": 404,
            "fetched_at": datetime.fromtimestamp(now, UTC),
        }
    )
    await reader.put(url, opts, gone)
    now += 2
    with focused("one page", 1000):
        assert await reader.get(url, opts) is None
