"""A site's Retry-After is shared across page reads, including bulk and discovery."""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import httpx
import pytest

from hearth import document_output
from hearth.cache import SQLiteCache
from hearth.config import PolicySettings, Settings
from hearth.connected_browser.protocol import Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.crawl import CrawlContext, crawl_site
from hearth.daemon.batch import batch_scrape
from hearth.daemon.schemas import BatchRequest
from hearth.engine import Engine
from hearth.engine.adapters import github, official, official_urls
from hearth.engine.direct import DirectClient
from hearth.evidence import render as render_evidence
from hearth.models import BlockInfo, Document, ScrapeOptions, SearchResponse, SearchResult
from hearth.output import render_batch, render_document, render_search
from hearth.policy import PolicyGate
from hearth.site_map import map_report
from hearth.site_reader import SiteReader

ROOT = "https://example-forum.com/"
OTHER = "https://other.example-forum.com/"


@dataclass
class Clock:
    now: float = 0
    sleeps: list[float] = field(default_factory=list)

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass
class Reader:
    engine: Engine
    gate: PolicyGate
    clock: Clock
    visits: list[str]


@pytest.fixture
async def reader(tmp_path: Path) -> AsyncIterator[Reader]:
    clock = Clock()
    visits: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        visits.append(str(request.url))
        if request.url.path == "/limit.txt":
            return httpx.Response(503, headers={"Retry-After": "3600"})
        return httpx.Response(200, text="A readable page.")

    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = PolicyGate(settings, clock=lambda: clock.now, sleep=clock.sleep, random=lambda: 0)
    async with Engine(settings, gate=gate, cache=SQLiteCache(tmp_path / "cache.db")) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(gate, transport=httpx.MockTransport(respond))
        yield Reader(engine, gate, clock, visits)


def assert_paused(doc: Document) -> None:
    assert doc.status == "blocked" and doc.block and doc.block.kind == "rate_limited"
    assert doc.http_status is None  # this read received no HTTP response
    assert "3600 s" in doc.block.evidence
    stamp = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC", doc.block.evidence)
    assert stamp
    end = datetime.fromisoformat(stamp[1]).replace(tzinfo=UTC)
    assert abs((end - doc.fetched_at).total_seconds() - 3600) <= 1
    assert "another source" in doc.block.suggestion
    assert "retry this url" not in render_document(doc).lower()


async def test_long_pause_returns_without_sleep_and_keeps_cached_page(reader: Reader) -> None:
    cached = ROOT + "cached.txt"
    assert (await reader.engine.scrape(cached)).ok
    first = await reader.engine.scrape(ROOT + "limit.txt")
    assert first.http_status == 503 and first.block and first.block.kind == "rate_limited"
    assert (await reader.engine.scrape(cached)).cached
    reader.clock.sleeps.clear()
    for seconds in (30, 90):
        doc = await reader.engine.scrape(ROOT + "other.txt", ScrapeOptions(timeout_s=seconds))
        assert_paused(doc)
    assert reader.clock.sleeps == []
    assert reader.visits == [cached, ROOT + "limit.txt"]


async def test_short_pause_waits_then_reads(reader: Reader) -> None:
    reader.gate.record_cooldown(ROOT, "5")
    doc = await reader.engine.scrape(ROOT + "short.txt", ScrapeOptions(timeout_s=6))
    assert doc.ok and reader.clock.sleeps == [5]
    assert reader.visits == [ROOT + "short.txt"]


async def test_mixed_batch_reads_the_other_host(reader: Reader, tmp_path: Path) -> None:
    reader.gate.record_cooldown(ROOT, "3600")
    urls = (ROOT + "one.txt", OTHER + "ok.txt", ROOT + "two.txt")
    docs = await batch_scrape(
        reader.engine, BatchRequest(urls=urls, cwd=str(tmp_path)), reader.engine.settings
    )
    assert_paused(docs[0])
    assert_paused(docs[2])
    assert docs[1].ok and reader.visits == [urls[1]]
    assert reader.clock.sleeps == []
    assert render_batch(docs).count("Status: BLOCKED (rate_limited)") == 2


async def test_batch_honours_the_time_left_in_the_call(reader: Reader, tmp_path: Path) -> None:
    reader.gate.record_cooldown(ROOT, "10")
    # Six seconds left in the 120 s batch. The page itself has its full 30 s.
    docs = await batch_scrape(
        reader.engine,
        BatchRequest(urls=(ROOT + "one.txt",), cwd=str(tmp_path)),
        reader.engine.settings,
        received=asyncio.get_running_loop().time() - 114,
    )
    assert docs[0].block and docs[0].block.kind == "rate_limited"
    assert reader.clock.sleeps == [] and reader.visits == []


async def test_map_and_crawl_skip_long_discovery_waits(reader: Reader, tmp_path: Path) -> None:
    urls: list[str] = []

    def absent(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(404)

    reader.gate.record_cooldown(ROOT, "3600")
    discovery = SiteReader(gate=reader.gate, transport=httpx.MockTransport(absent))
    try:
        report = await map_report(reader.engine, ROOT + "page.txt", reader=discovery)
        crawl = await crawl_site(
            reader.engine,
            ROOT + "page.txt",
            tmp_path / "crawl",
            context=CrawlContext(reader=discovery, roots=(tmp_path,)),
        )
    finally:
        await discovery.close()
    assert not urls and not reader.visits and reader.clock.sleeps == []
    assert not report.urls and any("limited requests" in note for note in report.notes)
    assert crawl.done and "limited requests" in (crawl.pages[0].title or "")


async def test_explicit_connected_read_honours_the_pause_before_dispatch(reader: Reader) -> None:
    browser = ConnectedBrowser(reader.gate)
    browser.connect(Hello(version=1, connected=True, origins=(ROOT.rstrip("/"),)))
    reader.gate.record_cooldown(ROOT, "3600")
    # No extension is running. A command would go unanswered.
    async with asyncio.timeout(0.8):
        doc = await browser.scrape(ROOT + "page", ScrapeOptions(timeout_s=30))
    assert_paused(doc)


async def test_new_pause_interrupts_a_read_already_waiting_for_the_host(
    reader: Reader, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = asyncio.Event()

    async def wait_for_spacing(seconds: float) -> None:
        assert seconds == 1
        waiting.set()
        await asyncio.Future[None]()

    monkeypatch.setattr(reader.gate, "_sleep", wait_for_spacing)
    async with reader.gate.slot(ROOT):
        reading = asyncio.create_task(reader.engine.scrape(ROOT + "queued.txt"))
        async with asyncio.timeout(1):
            await waiting.wait()
            reader.gate.record_cooldown(ROOT, "3600")
            doc = await reading
    assert_paused(doc)
    assert not reader.visits


async def test_a_remembered_503_shows_the_current_host_pause(reader: Reader) -> None:
    url = ROOT + "limit.txt"
    assert (await reader.engine.scrape(url)).http_status == 503
    reader.clock.now += 600
    remembered = await reader.engine.scrape(url)
    assert remembered.cached and remembered.http_status == 503
    reply = render_document(remembered)
    assert "3000 s" in reply and "UTC" in reply and "another source" in reply
    assert "fresh=true" not in reply
    assert reader.visits == [url]


async def test_stored_search_result_renders_the_time_left_at_display(
    reader: Reader, monkeypatch: pytest.MonkeyPatch
) -> None:

    reader.gate.record_cooldown(ROOT, "3600")
    url = ROOT + "one.txt"
    doc = await reader.engine.scrape(url)
    response = SearchResponse(
        query="one", cached=True, results=(SearchResult(url=url, title="One", document=doc),)
    )

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.fromtimestamp(doc.fetched_at.timestamp() + 600, UTC)

    monkeypatch.setattr(document_output, "datetime", Later)
    assert "3000 s" in render_search(response)


@pytest.mark.parametrize("paused", [ROOT, OTHER], ids=["page-host", "endpoint-host"])
async def test_adapter_obeys_only_its_endpoint_pause(
    reader: Reader, monkeypatch: pytest.MonkeyPatch, paused: str
) -> None:
    page = ROOT + "source/note.txt"
    endpoint = OTHER + "raw/note.txt"

    def target(url: str) -> tuple[str, str] | None:
        return ("blob", endpoint) if url == page else None

    # Only the URL mapping is synthetic. The adapter fetches and parses through the engine.
    monkeypatch.setattr(github, "target", target)
    reader.gate.record_cooldown(paused, "3600")
    doc = await reader.engine.scrape(page, ScrapeOptions(timeout_s=30))
    if paused == ROOT:
        assert doc.ok and doc.tier == "adapter" and "A readable page." in doc.markdown
        assert reader.visits == [endpoint]
    else:
        assert_paused(doc)
        assert doc.meta["host_pause_host"] == "other.example-forum.com"
        assert reader.visits == []
    assert reader.clock.sleeps == []


@pytest.mark.parametrize("with_readable_source", [False, True], ids=["all-paused", "mixed"])
def test_evidence_names_the_pause_and_points_away_from_it(with_readable_source: bool) -> None:
    fetched = datetime(2026, 11, 24, 16, tzinfo=UTC)
    reset = fetched.replace(minute=9)
    paused = Document(
        url=OTHER + "listing",
        final_url=OTHER + "listing",
        status="blocked",
        fetched_at=fetched,
        block=BlockInfo(
            kind="rate_limited", evidence="Host requested a pause.", suggestion="Wait."
        ),
        meta={"host_pause_host": "example-forum.com", "host_pause_until": str(reset.timestamp())},
    )
    docs = [paused]
    if with_readable_source:
        docs.append(
            Document(
                url=OTHER,
                final_url=OTHER,
                status="ok",
                markdown="The edition is current.",
                fetched_at=fetched,
            )
        )
    response = SearchResponse(
        query="Which edition?",
        results=tuple(SearchResult(url=doc.url, title="Edition") for doc in docs),
    )
    reply = render_evidence(response, docs, response.query, 1000)
    assert "[1] example-forum.com rate limited until 16:09 UTC" in reply
    hint = reply.splitlines()[0]
    assert "another source" in hint and "scrape" not in hint


async def test_paused_endpoints_skip_adapter_queues_and_reservations(
    reader: Reader, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = OTHER + "record"
    queued: list[str] = []
    reserved: list[str] = []

    @asynccontextmanager
    async def queue(url: str) -> AsyncIterator[None]:
        queued.append(url)
        yield

    def reserve(service: str, now: float, window: int, limit: int) -> bool:
        reserved.append(service)
        return True

    monkeypatch.setattr(
        github, "target", lambda url: ("blob", endpoint) if url.endswith(".txt") else None
    )
    monkeypatch.setattr(
        official_urls, "target", lambda url: official_urls.Record("ep_xml", "record", endpoint)
    )
    monkeypatch.setattr(reader.engine.endpoints, "paced_endpoint", queue)
    monkeypatch.setattr(official, "_reserve", reserve)
    reader.gate.record_cooldown(OTHER, "3600")
    for page in (ROOT + "source.txt", ROOT + "source.xml"):
        assert_paused(await reader.engine.scrape(page))
    assert (queued, reserved) == ([], [])
    assert reader.clock.sleeps == [] and reader.visits == []
