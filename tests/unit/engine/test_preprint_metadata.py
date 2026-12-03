import json
import time

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters import arxiv
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.direct.client import DirectClient
from hearth.models import ScrapeOptions
from hearth.ports import Admission
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_arxiv import _raw
from tests.unit.engine.test_pr_adapters_fetch import no_browser


def _atom(version: int, *, journal: bool = False) -> bytes:
    authors = "".join(f"<author><name>Writer {i}</name></author>" for i in range(1, 13))
    publication = (
        "<arxiv:journal_ref>Fixture Transactions 18, 2</arxiv:journal_ref>"
        "<arxiv:doi>10.1234/example</arxiv:doi>"
        if journal
        else ""
    )
    return f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
    <entry><id>http://arxiv.org/abs/2401.01234v{version}</id><title>Sample</title>
    <published>2024-01-01T23:00:00Z</published><updated>2024-01-0{version}T12:00:00Z</updated>
    {authors}{publication}<summary>Sample abstract.</summary></entry></feed>""".encode()


@pytest.mark.parametrize("path", ["abs", "html"])
@pytest.mark.parametrize("pinned", [True, False])
def test_arxiv_record_distinguishes_version_read_and_total(path: str, pinned: bool) -> None:
    item = arxiv.Paper("2401.01234")
    url = f"https://arxiv.org/{path}/2401.01234" + ("v1" if pinned else "")
    resources = [_raw(item.metadata_url, _atom(3, journal=True))]
    if pinned:
        original = (
            _atom(1)
            .replace(b"Writer 2<", b"Original coauthor<")
            .replace(b"Sample abstract.", b"Original abstract.")
        )
        resources.append(_raw(arxiv.Paper(item.identifier, "v1").metadata_url, original))
    md = arxiv.parse(url, resources, ScrapeOptions()).markdown
    assert "Authors: Writer 1, " in md and "Writer 10 (+2 more)" in md
    assert "Writer 11" not in md and "Submitted: 2024-01-01" in md
    assert ("Version: v1 of 3 (2024-01-01)" if pinned else "Version: v3 of 3 (2024-01-03)") in md
    source = " (arXiv v3)" if pinned else ""
    assert f"Journal reference{source}: Fixture Transactions 18, 2" in md
    assert f"Published DOI{source}: [10.1234/example]" in md
    assert ("Original coauthor" in md and "Original abstract." in md) == pinned


@pytest.mark.parametrize("arxiv_id", ["2401.01234", "2401.99999"])
def test_openalex_supplies_publication_only_for_the_same_preprint(arxiv_id: str) -> None:
    item = arxiv.Paper("2401.01234")
    doi = "https://doi.org/10.1234/published"
    work = {
        "id": "https://openalex.org/W1",
        "doi": doi,
        "biblio": {"volume": "12", "first_page": "P3"},
        "locations": [
            {"doi": "https://doi.org/10.48550/arxiv." + arxiv_id, "source": {"type": "repository"}},
            {
                "doi": doi,
                "source": {"type": "journal", "display_name": "Synthetic Journal"},
                "version": "publishedVersion",
                "is_published": True,
            },
        ],
    }
    resources = [_raw(item.metadata_url, _atom(3)), _raw(item.work_url, json.dumps(work).encode())]
    md = arxiv.parse("https://arxiv.org/abs/2401.01234", resources, ScrapeOptions()).markdown
    assert ("Journal reference (OpenAlex): Synthetic Journal 12, P3" in md) == (
        arxiv_id == item.identifier
    )
    assert ("Published DOI (OpenAlex): [10.1234/published]" in md) == (arxiv_id == item.identifier)


@pytest.mark.parametrize("service", ["biorxiv", "medrxiv"])
@pytest.mark.parametrize("has_publication", [False, True])
def test_rxiv_keeps_versioned_page_and_adds_only_its_journal_record(
    service: str, has_publication: bool
) -> None:
    url = f"https://www.{service}.org/content/10.1101/2024.01.01.123456v2"
    html = f"""<html><head><title>Revised title</title>
    <meta name="citation_public_url" content="{url}"></head>
    <body><main><h1>Revised title</h1><p>Revised authors and abstract.</p>
    <h2>Data availability</h2><p>The versioned page's disclosure.</p></main></body></html>"""
    doi = "10.1101/2024.01.01.123456"
    publication = {
        "preprint_doi": doi if has_publication else "10.1101/other",
        "preprint_platform": service,
        "published_doi": "10.1234/example",
        "published_journal": "Fixture Journal",
        "preprint_title": "Old title",
    }
    resources = (
        _raw(url, html.encode()),
        _raw(
            f"https://api.biorxiv.org/pubs/{service}/{doi}",
            json.dumps({"collection": [publication]}).encode(),
        ),
    )
    doc = AdapterCapture("rxiv", url, resources).parse(ScrapeOptions())
    assert doc.ok and "Version: v2" in doc.markdown and "Revised title" in doc.markdown
    assert (
        "Revised authors and abstract" in doc.markdown
        and "versioned page's disclosure" in doc.markdown
    )
    assert "Old title" not in doc.markdown
    assert ("Now published in Fixture Journal" in doc.markdown) == has_publication
    assert ("10.1234/example" in doc.markdown) == has_publication


async def test_missing_publication_record_keeps_the_identified_article_column() -> None:
    url = "https://www.biorxiv.org/content/10.1101/123456"
    page = f"""<html><head><title>Sample | bioRxiv</title>
    <meta name="citation_public_url" content="{url}v3"></head><body>
    <div class="main-content-wrapper"><h1>Sample</h1><p>Authors and disclosures.</p></div>
    <aside><h2>Share on social media</h2><p>The repeated title.</p></aside></body></html>"""
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        address = str(request.url)
        calls.append(address)
        if address == url:
            return httpx.Response(200, text=page)
        assert address == "https://api.biorxiv.org/pubs/biorxiv/10.1101/123456"
        return httpx.Response(404)

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(handle)) as direct:
        ctx = FetchContext(url, direct, SchemeGate(), no_browser, Settings(), time.monotonic() + 8)
        capture = await fetch(ctx, ScrapeOptions())
    assert capture and len(calls) == 2
    doc = capture.parse(ScrapeOptions())
    assert doc.title == "Sample | bioRxiv" and doc.tier == doc.content_type == "adapter"
    assert "Version: v3" in doc.markdown and "Authors and disclosures" in doc.markdown
    assert "Publication lookup unavailable" in doc.markdown
    assert "Now published" not in doc.markdown and "social media" not in doc.markdown


@pytest.mark.parametrize("status", [403, 200])
async def test_unverified_landing_page_uses_the_requested_public_record_version(
    status: int,
) -> None:
    doi = "10.1101/123456"
    url = f"https://www.biorxiv.org/content/{doi}v2"
    row = {
        "doi": doi,
        "server": "bioRxiv",
        "authors": "A. Writer",
        "date": "2022-10-31",
        "title": "Revised record",
        "abstract": "The revised findings.",
        "version": "2",
    }
    pub = {
        "preprint_doi": doi,
        "preprint_platform": "bioRxiv",
        "published_doi": "10.1234/fixture",
        "published_journal": "Fixture Journal",
    }

    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url) == url:
            return httpx.Response(
                status, text=f'<meta name="citation_public_url" content="{url[:-2]}">'
            )
        if str(request.url) == f"https://api.biorxiv.org/details/biorxiv/{doi}":
            return httpx.Response(
                200, json={"collection": [dict(row, version="3", title="Later"), row]}
            )
        assert str(request.url) == f"https://api.biorxiv.org/pubs/biorxiv/{doi}"
        return httpx.Response(200, json={"collection": [pub]})

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(handle)) as direct:
        ctx = FetchContext(url, direct, SchemeGate(), no_browser, Settings(), time.monotonic() + 8)
        captured = await fetch(ctx, ScrapeOptions())
        assert captured is not None
        doc, captured = await captured.read(ctx, ScrapeOptions())
    assert captured.parse(ScrapeOptions()).markdown == doc.markdown
    assert doc.title == "Revised record" and "The revised findings." in doc.markdown
    assert "Version: v2 · Now published in Fixture Journal" in doc.markdown
    assert "10.1234/fixture" in doc.markdown and "Later" not in doc.markdown


async def test_one_attempt_host_goes_straight_to_its_page_reader() -> None:
    class OneAttempt(SchemeGate):
        async def allows(self, url: str) -> Admission:
            return Admission(allowed=True, retry_on_block=False)

    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unrequested adapter read: {request.url}")

    gate = OneAttempt()
    url = "https://www.biorxiv.org/content/10.1101/123456v2"
    async with DirectClient(gate, transport=httpx.MockTransport(unexpected)) as direct:
        ctx = FetchContext(url, direct, gate, no_browser, Settings(), time.monotonic() + 8)
        assert await fetch(ctx, ScrapeOptions()) is None


@pytest.mark.parametrize("companion", [b"not an Atom feed", _atom(1, journal=True)])
def test_unusable_latest_entry_does_not_corrupt_a_pinned_read(companion: bytes) -> None:
    item = arxiv.Paper("2401.01234", "v2")
    resources = [
        _raw(item.metadata_url, _atom(2)),
        _raw(arxiv.Paper(item.identifier).metadata_url, companion),
        _raw(item.work_url, b"not an OpenAlex record"),
    ]
    doc = arxiv.parse("https://arxiv.org/abs/2401.01234v2", resources, ScrapeOptions())
    assert "Version: v2 (2024-01-02)" in doc.markdown and "of 1" not in doc.markdown
    assert "Publication lookup unavailable" in doc.markdown
    assert "Published DOI" not in doc.markdown and "Cited by" not in doc.markdown
