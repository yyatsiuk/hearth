import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.crawl.run import CrawlContext, crawl_site
from hearth.daemon.batch import batch_scrape
from hearth.engine.adapters.common import document as adapter_document
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import CrawlOptions, ScrapeOptions
from hearth.output.render import render_batch, render_document, save_document
from hearth.tools.requests import BatchRequest
from tests.support.fake_engine import FakeEngine
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_extraction import n

URL = "https://example.com/short"


# A page with no text at all is an error, not a thin page (test_check_and_blank_pages.py).
@pytest.mark.parametrize("words", [1, 49, 50])
async def test_html_threshold_reaches_header_and_cache(words: int, tmp_path: Path) -> None:
    snapshot = PageSnapshot(URL, URL, n("body", "", n("p", "word " * words)))
    doc = from_snapshot(snapshot, ScrapeOptions())
    assert doc.status == "ok"
    assert ("thin_content" in doc.diagnostics.warnings) is (words < 50)
    assert ("Warnings: thin_content" in render_document(doc)) is (words < 50)
    cache = SQLiteCache(tmp_path / "cache.db")
    await cache.put(URL, ScrapeOptions(), doc)
    assert (await cache.get(URL, ScrapeOptions()) is None) is (words < 50)


@pytest.mark.parametrize("rows", [9, 24])
async def test_markdown_table_syntax_does_not_count_as_content(rows: int, tmp_path: Path) -> None:
    table = n(
        "table",
        "",
        n("tr", "", n("th", "Name"), n("th", "Value")),
        *(n("tr", "", n("td", f"item{i}"), n("td", "one")) for i in range(rows)),
    )
    doc = from_snapshot(PageSnapshot(URL, URL, n("body", "", table)), ScrapeOptions())
    assert doc.ok and "| Name | Value |" in doc.markdown
    assert ("thin_content" in doc.diagnostics.warnings) is (rows == 9)
    cache = SQLiteCache(tmp_path / "cache.db")
    await cache.put(URL, ScrapeOptions(), doc)
    assert (await cache.get(URL, ScrapeOptions()) is None) is (rows == 9)


@pytest.mark.parametrize("kind,body", [("text/plain", b"Hello"), ("application/json", b"{}")])
def test_naturally_short_resources_are_exempt(kind: str, body: bytes) -> None:
    raw = RawResource(URL, URL, 200, {"content-type": kind}, body, datetime.now(UTC))
    doc = from_raw(raw)
    assert doc is not None and doc.ok and "thin_content" not in doc.diagnostics.warnings
    adapted = adapter_document(URL, "Title", "Short answer", ScrapeOptions())
    assert "thin_content" not in adapted.diagnostics.warnings


@pytest.mark.parametrize("operation", ["crawl", "batch"])
async def test_thin_warning_survives_file_indexes(operation: str, tmp_path: Path) -> None:
    snapshot = PageSnapshot(URL, URL, n("body", "", n("p", "Canvas application")))
    doc = from_snapshot(snapshot, ScrapeOptions())
    engine = FakeEngine({URL: doc})
    if operation == "crawl":
        await crawl_site(
            engine,
            URL,
            tmp_path,
            CrawlOptions(respect_robots=False),
            context=CrawlContext(roots=(tmp_path,)),
        )
    else:
        await batch_scrape(
            engine, BatchRequest(cwd=str(tmp_path), urls=(URL,), out_dir=str(tmp_path)), Settings()
        )
    assert "thin_content" in (tmp_path / "index.md").read_text(encoding="utf-8")
    assert "thin_content" in (tmp_path / "index.json").read_text(encoding="utf-8")
    pages = await asyncio.to_thread(
        lambda: [path for path in tmp_path.glob("*.md") if path.name != "index.md"]
    )
    assert len(pages) == 1
    assert 'warnings: ["thin_content"]' in pages[0].read_text(encoding="utf-8")


def test_saved_batch_header_retains_warning() -> None:
    doc = from_snapshot(PageSnapshot(URL, URL, n("p", "Canvas application")), ScrapeOptions())
    saved = doc.model_copy(update={"saved_path": "/tmp/hearth-example.md"})
    assert "Warnings: thin_content" in render_batch((saved,))


@pytest.mark.parametrize("words", [2, 50])
def test_saved_page_front_matter_retains_warnings(words: int, tmp_path: Path) -> None:
    doc = from_snapshot(PageSnapshot(URL, URL, n("p", "word " * words)), ScrapeOptions())
    path = Path(save_document(doc, tmp_path / "page.md", (tmp_path,)))
    header = path.read_text(encoding="utf-8").split("---\n", 2)[1]
    warnings = [
        line.removeprefix("warnings: ")
        for line in header.splitlines()
        if line.startswith("warnings: ")
    ]
    assert warnings, header
    assert json.loads(warnings[0]) == (["thin_content"] if words < 50 else [])


def test_thin_pdf_is_warned() -> None:
    body = PdfBuilder().page().text(72, 72, "Short readable document.").build()
    raw = RawResource(URL, URL, 200, {"content-type": "application/pdf"}, body, datetime.now(UTC))
    doc = from_raw(raw)
    assert doc is not None and doc.ok
    assert "thin_content" in doc.diagnostics.warnings


def test_pdf_heading_markup_does_not_hide_thin_content() -> None:
    pdf = PdfBuilder().page().text(72, 72, "Title", size=22)
    for row in range(4):
        pdf.text(72, 110 + row * 20, "word " * 12, size=11)
    raw = RawResource(
        URL, URL, 200, {"content-type": "application/pdf"}, pdf.build(), datetime.now(UTC)
    )
    doc = from_raw(raw)
    assert doc is not None and doc.ok and "# Title" in doc.markdown
    assert "thin_content" in doc.diagnostics.warnings
