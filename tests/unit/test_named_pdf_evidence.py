"""A question about a named report can refer to pages after the ordinary preview."""

import asyncio
from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.pdf.reader import PDF_PAGE_CAP
from hearth.models import Document, ScrapeOptions
from tests.support.fake_engine import FakeEngine
from tests.support.pdf_builder import PdfBuilder
from tests.unit.test_evidence_connected import ask, tool


async def test_named_pdf_quotes_a_passage_after_the_default_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.org/download"
    pdf = PdfBuilder()
    for i in range(PDF_PAGE_CAP):
        pdf.page().text(72, 72, f"Inventory page {i + 1}")
    finding = "The final copper inventory is 179 ingots."
    pdf.page().text(72, 72, finding)
    raw = RawResource(
        url, url, 200, {"content-type": "application/pdf"}, pdf.build(), datetime.now(UTC)
    )

    class Report(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            doc = await asyncio.to_thread(from_raw, raw)
            assert doc is not None
            return doc

    async with tool(monkeypatch, Report(), any_site=False) as (http, _):
        text = await ask(http, question="final copper inventory ingots", urls=[url], wait_s=10)
    assert finding in text
