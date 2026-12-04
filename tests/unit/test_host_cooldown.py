"""A site's Retry-After is shared across page reads, including bulk and discovery."""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from hearth.answers.evidence.compose import render as render_evidence
from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, Settings
from hearth.connected_browser.protocol import Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.crawl.run import CrawlContext, crawl_site
from hearth.crawl.site_map import map_report
from hearth.crawl.site_reader import SiteReader
from hearth.daemon.batch import batch_scrape
from hearth.engine import Engine
from hearth.engine.adapters import github, official, official_urls
from hearth.engine.challenge.guard import NetworkGuard
from hearth.engine.direct.client import DirectClient
from hearth.models import BlockInfo, Document, ScrapeOptions, SearchResponse, SearchResult
from hearth.output.document import status as document_output
from hearth.output.render import render_batch, render_document, render_search
from hearth.policy.gate import PolicyGate
from hearth.tools.requests import BatchRequest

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
        if request.url.path in {"/limit.txt", "/also-limited.txt", "/third-limited.txt"}:
            return httpx.Response(503, headers={"Retry-After": "3600"})
        if request.url.path == "/too-many.txt":
            return httpx.Response(429, headers={"Retry-After": "3600"})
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
    first = await reader.engine.scrape(ROOT + "too-many.txt")
    assert first.http_status == 429 and first.block and first.block.kind == "rate_limited"
    assert (await reader.engine.scrape(cached)).cached
    reader.clock.sleeps.clear()
    for seconds in (30, 90):
        doc = await reader.engine.scrape(ROOT + "other.txt", ScrapeOptions(timeout_s=seconds))
        assert_paused(doc)
        assert doc.block and "example-forum.com limited requests" in doc.block.evidence
    assert reader.clock.sleeps == []
    assert reader.visits == [cached, ROOT + "too-many.txt"]


async def test_maintenance_pauses_only_the_address_and_batches_can_read_a_sibling(
    reader: Reader, tmp_path: Path
) -> None:
    page, sibling = ROOT + "limit.txt", ROOT + "other.txt"
    assert (await reader.engine.scrape(page)).http_status == 503
    repeat = await reader.engine.scrape(page + "#table", ScrapeOptions(fresh=True))
    assert_paused(repeat)
    assert repeat.block and f"Address {page} asked to wait" in repeat.block.evidence
    assert reader.clock.sleeps == [] and reader.visits == [page]

    docs = await batch_scrape(
        reader.engine,
        BatchRequest(urls=(page, sibling), cwd=str(tmp_path)),
        reader.engine.settings,
    )
    assert docs[0].block and f"Address {page} asked to wait" in render_batch(docs)
    assert docs[1].ok and reader.visits == [page, sibling]
    assert reader.clock.sleeps == [2]
    search = SearchResponse(
        query="Which edition?",
        results=(SearchResult(url=page, title="Edition"), SearchResult(url=sibling, title="Other")),
    )
    assert "address rate limited until" in render_evidence(search, docs, search.query, 1000)


async def test_two_paused_tables_leave_a_sibling_readable_and_its_success_resets_the_host(
    reader: Reader,
) -> None:
    first, second, third = (
        ROOT + name for name in ("limit.txt", "also-limited.txt", "third-limited.txt")
    )
    sibling = ROOT + "other.txt"
    assert (await reader.engine.scrape(first)).http_status == 503
    assert (await reader.engine.scrape(second)).http_status == 503
    assert (await reader.engine.scrape(sibling)).ok
    assert reader.clock.sleeps == [2, 4]
    for address, seconds in ((first, 3594), (second, 3596)):
        refusal = await reader.engine.scrape(address, ScrapeOptions(fresh=True))
        assert refusal.http_status is None and refusal.block
        assert f"Address {address} asked to wait" in refusal.block.evidence
        assert f"{seconds} s" in refusal.block.evidence
    assert (await reader.engine.scrape(third)).http_status == 503
    assert (await reader.engine.scrape(ROOT + "remaining.txt")).ok
    assert reader.clock.sleeps == [2, 4, 1, 2]
    assert reader.visits == [first, second, sibling, third, ROOT + "remaining.txt"]


async def test_expired_address_is_not_evidence_of_a_site_outage(reader: Reader) -> None:
    assert (await reader.engine.scrape(ROOT + "limit.txt")).http_status == 503
    reader.clock.now += 3600
    assert (await reader.engine.scrape(ROOT + "also-limited.txt")).http_status == 503
    assert (await reader.engine.scrape(ROOT + "other.txt")).ok


async def test_discovery_maintenance_does_not_pause_a_page(reader: Reader) -> None:
    url = ROOT + "robots.txt"
    visits = []

    def respond(request: httpx.Request) -> httpx.Response:
        visits.append(str(request.url))
        return httpx.Response(503, headers={"Retry-After": "3600"})

    discovery = SiteReader(gate=reader.gate, transport=httpx.MockTransport(respond))
    try:
        assert (await discovery.fetch(url, ROOT)).status == 503
        repeat = await discovery.fetch(url, ROOT)
        assert repeat.pause and f"Address {url} asked to wait" in repeat.pause
        assert (await reader.engine.scrape(ROOT + "other.txt")).ok
    finally:
        await discovery.close()
    assert visits == [url]


@pytest.mark.parametrize(
    ("kind", "frame", "status"),
    [
        ("Document", "child", 429),
        ("Script", "main", 503),
        ("Image", "main", 503),
        ("XHR", "main", 503),
    ],
)
async def test_recovery_subresource_cannot_set_a_document_or_host_pause(
    reader: Reader, kind: str, frame: str, status: int
) -> None:
    async def send(*args: object) -> dict[str, object]:
        return {}

    browser = SimpleNamespace(cdp=SimpleNamespace(send=send), session_id="session", target_id="tab")
    guard = NetworkGuard(browser, reader.gate, {})
    guard.main_frame = "main"
    await guard.response_headers(
        {
            "requestId": "resource",
            "request": {"url": ROOT + "asset"},
            "resourceType": kind,
            "frameId": frame,
            "responseStatusCode": status,
            "responseHeaders": [{"name": "Retry-After", "value": "3600"}],
        }
    )
    assert guard.response is None and guard.failure is None and not guard.retry_after
    assert reader.gate.cooldown_past(ROOT + "asset", asyncio.get_running_loop().time() + 30) is None
    assert (await reader.engine.scrape(ROOT + "other.txt")).ok
    assert reader.clock.sleeps == []


async def test_short_pause_waits_then_reads(reader: Reader) -> None:
    reader.gate.record_cooldown(ROOT, "5", http_status=429)
    doc = await reader.engine.scrape(ROOT + "short.txt", ScrapeOptions(timeout_s=6))
    assert doc.ok and reader.clock.sleeps == [5]
    assert reader.visits == [ROOT + "short.txt"]


async def test_mixed_batch_reads_the_other_host(reader: Reader, tmp_path: Path) -> None:
    reader.gate.record_cooldown(ROOT, "3600", http_status=429)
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
    reader.gate.record_cooldown(ROOT, "10", http_status=429)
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

    reader.gate.record_cooldown(ROOT, "3600", http_status=429)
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
    reader.gate.record_cooldown(ROOT, "3600", http_status=429)
    # No extension is running. A command would go unanswered.
    async with asyncio.timeout(0.8):
        doc = await browser.scrape(ROOT + "page", ScrapeOptions(timeout_s=30))
    assert_paused(doc)


@pytest.mark.parametrize("status", [429, 503])
async def test_new_pause_interrupts_a_read_already_waiting_for_the_host(
    reader: Reader, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    waiting = asyncio.Event()
    page = ROOT + "queued.txt"

    async def wait_for_spacing(seconds: float) -> None:
        assert seconds == 1
        waiting.set()
        await asyncio.Future[None]()

    monkeypatch.setattr(reader.gate, "_sleep", wait_for_spacing)
    async with reader.gate.slot(ROOT):
        reading = asyncio.create_task(reader.engine.scrape(page))
        async with asyncio.timeout(1):
            await waiting.wait()
            reader.gate.record_cooldown(ROOT if status == 429 else page, "3600", http_status=status)
            doc = await reading
    assert_paused(doc)
    assert doc.meta.get("host_pause_address") == (page if status == 503 else None)
    assert not reader.visits


async def test_a_remembered_503_shows_the_current_address_pause(reader: Reader) -> None:
    url = ROOT + "limit.txt"
    assert (await reader.engine.scrape(url)).http_status == 503
    reader.clock.now += 600
    remembered = await reader.engine.scrape(url)
    assert remembered.cached and remembered.http_status == 503
    reply = render_document(remembered)
    assert f"Address {url} asked to wait" in reply
    assert "3000 s" in reply and "UTC" in reply and "another source" in reply
    assert "fresh=true" not in reply
    assert reader.visits == [url]


async def test_stored_search_result_renders_the_time_left_at_display(
    reader: Reader, monkeypatch: pytest.MonkeyPatch
) -> None:

    reader.gate.record_cooldown(ROOT, "3600", http_status=429)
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
    reader.gate.record_cooldown(paused, "3600", http_status=429)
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
    reader.gate.record_cooldown(OTHER, "3600", http_status=429)
    for page in (ROOT + "source.txt", ROOT + "source.xml"):
        assert_paused(await reader.engine.scrape(page))
    assert (queued, reserved) == ([], [])
    assert reader.clock.sleeps == [] and reader.visits == []
