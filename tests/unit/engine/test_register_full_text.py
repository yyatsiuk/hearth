"""Federal Register records and their publisher-hosted document text."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from hearth import __version__
from hearth.answers.evidence.compose import render as render_evidence
from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.models import (
    Document,
    EngineHealth,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
)
from hearth.output.batch import render_batch
from hearth.output.document import render_document
from hearth.output.render import save_document
from hearth.ports import Admission
from hearth.reading.focus import focused
from hearth.search.client import SearxngClient
from hearth.search.health import status as search_status
from hearth.search.output import render_search
from tests.support.engine_defaults import NullCache, SchemeGate

BASE = "https://www.federalregister.gov"
NUMBER = "2099-01234"
PAGE = f"{BASE}/documents/2099/04/02/{NUMBER}/example-publication"
API = f"{BASE}/api/v1/documents/{NUMBER}.json"
HTML = f"{BASE}/documents/full_text/html/2099/04/02/{NUMBER}.html"
PDF = f"https://www.govinfo.gov/content/pkg/FR-2099-04-02/pdf/{NUMBER}.pdf"
RECORD = {
    "document_number": NUMBER,
    "publication_date": "2099-04-02",
    "html_url": PAGE,
    "pdf_url": PDF,
    "body_html_url": HTML,
    "full_text_xml_url": HTML.replace("/html/", "/xml/").replace(".html", ".xml"),
    "title": "Example publication",
    "citation": "200 FR 400",
    "type": "Proposed Rule",
    "agencies": [{"name": "Example publisher"}],
    "start_page": 400,
    "end_page": 410,
    "abstract": "This publication discusses filing arrangements.",
    "docket_ids": ["EXAMPLE-001", "EXAMPLE-002"],
    "regulation_id_numbers": ["0000-AB00"],
    "cfr_references": [{"title": 99, "part": "88"}],
}

BODY = (
    """
<div class="preamble">
<div class="document-headings">
  <div class="fr-seal-block"><p>Publisher tooltip that should never appear.</p></div>
  <div class="content-block"><p>Printed header</p></div>
</div>
<h1>Opening statement</h1>
<p>A brief introduction.</p></div>
<div class="supplemental-info">
<h1>Supplementary information</h1>
    """
    + "".join(f"<p>Background paragraph {i}. General discussion.</p>" for i in range(300))
    + """
<h2>Calibration intervals</h2>
<p>The calibration certificate expires exactly 37 days after issue.<sup>[<a
 class="footnote-reference" href="#footnote-1">1</a>]</sup></p>
<span class="printed-page-inline unprinted-element">printed page ornament</span>
<table><caption>Periodic fees</caption>
<thead><tr><th>Category</th><th>Amount</th></tr></thead>
<tbody><tr><td>Standard</td><td>$42</td></tr></tbody></table>
<div class="section">
 <div class="sectno sectno-reference"><a href="#toc-1">§ 88.4</a></div>
 <div class="section-subject">Filing threshold.</div>
 <p>Use the standard cap.</p>
</div>
</div>
<div class="footnotes">
 <p class="footnote" id="footnote-1">1. A separately issued replacement starts a new interval.
 <a class="back" href="#citation-1">Back to citation</a></p>
</div>
<div class="end-matter"><p>Last paragraph of the publication.</p></div>
"""
)
QUESTION = "calibration certificate expiration interval"
ANSWER = "expires exactly 37 days after issue"


class RecordGate(SchemeGate):
    def __init__(self, *, deny_full_text: bool = False) -> None:
        self.admitted: list[str] = []
        self.deny_full_text = deny_full_text

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        self.admitted.append(url)
        if self.deny_full_text and url == HTML:
            yield Admission(allowed=False, reason="Fixture denied companion")
        else:
            yield await self.allows(url)


class Publisher:
    def __init__(self, *, body_html_url: str = HTML, failure: str = "") -> None:
        self.calls: list[str] = []
        self.body_html_url = body_html_url
        self.failure = failure

    async def respond(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert request.method == "GET"
        assert request.headers["User-Agent"] == f"hearth/{__version__}"
        assert "Cookie" not in request.headers and "Authorization" not in request.headers
        assert url in {API, HTML}
        self.calls.append(url)
        if url == API:
            return httpx.Response(200, json={**RECORD, "body_html_url": self.body_html_url})
        if self.failure == "timeout":
            await asyncio.sleep(3)
        if self.failure == "redirect":
            return httpx.Response(302, headers={"location": "https://example.com/"})
        if self.failure == "invalid":
            return httpx.Response(200, text="<h1>Service unavailable</h1>")
        return httpx.Response(200, text=BODY, headers={"Content-Type": "text/html; charset=utf-8"})


@asynccontextmanager
async def reader(
    gate: RecordGate, publisher: Publisher, cache: SQLiteCache | None = None
) -> AsyncIterator[Engine]:
    async with Engine(
        settings=Settings(),
        gate=gate,
        cache=cache or NullCache(),
        direct=DirectClient(gate, transport=httpx.MockTransport(publisher.respond)),
    ) as engine:
        yield engine


async def test_document_passages_navigation_and_full_save(tmp_path: Path) -> None:
    gate, publisher = RecordGate(), Publisher()
    cache = SQLiteCache(path=tmp_path / "cache.sqlite")
    await cache.put(PAGE, ScrapeOptions(), old_record(PAGE))
    async with reader(gate, publisher, cache) as engine:
        doc = await engine.scrape(PAGE)
        cached = await engine.scrape(PAGE)
        assert publisher.calls == [API, HTML]
        full = await engine.scrape(PAGE, ScrapeOptions(mode="full"))
    assert doc.ok and full.ok and cached.cached
    assert doc.markdown == full.markdown == cached.markdown
    assert publisher.calls == gate.admitted == [API, HTML, API, HTML]
    assert "Publisher tooltip" not in doc.markdown and "printed page ornament" not in doc.markdown
    assert "Printed header" in doc.markdown
    assert doc.markdown.count("Periodic fees") == 1 and "| Standard | $42 |" in doc.markdown
    assert "A separately issued replacement" in doc.markdown
    assert "Back to citation" not in doc.markdown

    plain = render_document(doc, 4000)
    for text in ("EXAMPLE-001", "EXAMPLE-002", "0000-AB00", "99 CFR", "Calibration intervals"):
        assert text in plain
    assert "Full text" in plain and "Last paragraph" not in plain
    assert "EXAMPLE-001" in render_document(doc, 1200, query="docket identifier")
    focused = render_document(doc, 2500, query=QUESTION)
    opening = focused.index("--- page content")
    citation = focused.index(f"Federal Register document {NUMBER}")
    assert opening < citation < focused.index(ANSWER)
    assert "200 FR 400" in focused and "Example publisher" in focused
    assert ANSWER in render_document(doc, 2500, section="Calibration intervals")
    assert "Use the standard cap" in render_document(doc, 1000, section="§ 88.4")
    assert ANSWER in render_document(doc, 500, offset=doc.markdown.index(ANSWER) - 28)
    path = Path(save_document(full, tmp_path / "full.md", (tmp_path,)))
    assert (await asyncio.to_thread(path.read_text)).endswith("Last paragraph of the publication.")


async def test_the_title_is_charged_to_the_passage_budget_once() -> None:
    gate, publisher = RecordGate(), Publisher()
    async with reader(gate, publisher) as engine:
        doc = await engine.scrape(PAGE)
    title = doc.markdown.partition("\n\n")[0]
    limit = 360  # 379 were needed while the title counted in the citation and in the excerpt

    reply = render_document(doc, limit, query=QUESTION)

    content = reply.split(" ---\n", 1)[1].split("\n--- end of page content", 1)[0]
    assert ANSWER in content
    assert content.count(title) == 1
    assert len(content) <= limit


def old_record(url: str) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="ok",
        content_type="adapter",
        tier="adapter",
        markdown="# Old record",
        fetched_at=datetime.now(UTC),
    )


async def test_native_address_has_the_same_passages_in_aggregates(tmp_path: Path) -> None:
    gate, publisher = RecordGate(), Publisher()
    cache = SQLiteCache(path=tmp_path / "cache.sqlite")
    async with reader(gate, publisher, cache) as engine:
        doc = await engine.scrape(API)
        with focused(QUESTION, 5000):
            again = await engine.scrape(API)
        assert doc.ok and again.cached and publisher.calls == [API, HTML]
        with focused("$.docket_ids[0]", 1000):
            exact = await engine.scrape(API)
        assert exact.meta.get("focused_read") and "EXAMPLE-001" in exact.markdown
        assert (
            exact.cached and "EXAMPLE-002" not in exact.markdown and publisher.calls == [API, HTML]
        )
    assert ANSWER in render_batch((doc,), 5000, QUESTION)
    response = SearchResponse(
        query=QUESTION,
        results=(SearchResult(title="Example publication", url=doc.url, document=doc),),
    )
    assert ANSWER in render_search(response)
    evidence = render_evidence(response, (doc,), QUESTION, 4000)
    assert f"Federal Register document {NUMBER}" in evidence
    assert evidence.index(f"Federal Register document {NUMBER}") < evidence.index(ANSWER)


async def test_native_query_first_keeps_the_whole_record(tmp_path: Path) -> None:
    gate, publisher = RecordGate(), Publisher()
    async with reader(gate, publisher, SQLiteCache(path=tmp_path / "cache.db")) as engine:
        with focused("$.docket_ids[0]", 1000):
            part = await engine.scrape(API)
        whole = await engine.scrape(API)
    assert part.ok and "EXAMPLE-001" in part.markdown and "EXAMPLE-002" not in part.markdown
    assert whole.cached and "EXAMPLE-002" in whole.markdown and ANSWER in whole.markdown
    assert publisher.calls == [API, HTML]


async def test_search_re_reads_an_old_cached_attachment(tmp_path: Path) -> None:
    gate, publisher = RecordGate(), Publisher()
    cache = SQLiteCache(path=tmp_path / "cache.sqlite")
    options = SearchOptions(scrape_top=1, max_results=1)
    sources = ("first", "second")
    response = SearchResponse(
        query=QUESTION,
        results=(
            SearchResult(title=QUESTION, url=PAGE, document=old_record(PAGE), engines=sources),
        ),
        engines=tuple(EngineHealth(name=e, ok=True) for e in sources),
    )
    await cache.put_search(
        QUESTION, options, response, status_of=search_status, endpoint=Settings().search.searxng_url
    )

    def unexpected_search(_: httpx.Request) -> httpx.Response:
        raise AssertionError("Refreshing a cached attachment must not contact a search backend")

    async with reader(gate, publisher, cache) as engine:
        search = SearxngClient(
            Settings().search,
            engine=engine,
            cache=cache,
            transport=httpx.MockTransport(unexpected_search),
        )
        try:
            found = await search.search(QUESTION, options)
        finally:
            await search.close()
    assert found.cached and publisher.calls == [API, HTML]
    assert ANSWER in render_search(found)


@pytest.mark.parametrize(
    "failure", ["redirect", "invalid", "timeout", "denied", "wrong_url", "missing"]
)
async def test_companion_failure_leaves_record_and_pdf(failure: str) -> None:
    urls = {"wrong_url": HTML.replace(NUMBER, "2099-12345"), "missing": ""}
    gate = RecordGate(deny_full_text=failure == "denied")
    publisher = Publisher(body_html_url=urls.get(failure, HTML), failure=failure)
    async with reader(gate, publisher) as engine:
        doc = await engine.scrape(PAGE, ScrapeOptions(timeout_s=2))
    assert doc.ok
    assert "Full text was not read" in render_document(doc, query=QUESTION)
    assert PDF in render_document(doc, 1200, query="docket identifier")
    response = SearchResponse(
        query=QUESTION, results=(SearchResult(url=PAGE, title="Example publication"),)
    )
    evidence = render_evidence(response, (doc,), QUESTION, 4000)
    assert "Full text was not read" in evidence and PDF in evidence
    assert "EXAMPLE-001" in doc.markdown
    assert publisher.calls == (
        [API] if failure in {"denied", "wrong_url", "missing"} else [API, HTML]
    )
