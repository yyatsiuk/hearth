"""The pages a deep search orders by are asked over plain HTTP before Chrome is started."""

import asyncio
import time
from http.server import BaseHTTPRequestHandler
from threading import Lock

import httpx
import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import network_slot
from hearth.request_context import checking_page_date, standing_in
from hearth.search.deep import read_pages
from tests.support.engine_defaults import SchemeGate
from tests.support.loopback_site import serve_loopback
from tests.unit.engine.test_http_first_router import ARTICLE, HOST, Site, browser_document
from tests.unit.engine.test_http_first_stand_in import Cache

SETTINGS = Settings(http_first={"enabled": True})
URLS = [HOST + "/first", "https://manual.example-library.org/second"]
SHELL = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'


async def test_a_plain_reading_that_passes_answers_and_chrome_is_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    cache = Cache()
    async with Engine(SETTINGS, gate=SchemeGate(), cache=cache, passes=None) as engine:
        reads = await read_pages(engine, URLS, 5.0)
        assert not engine.http_first._tasks  # nothing of the search runs on
    assert site.renders == [] and sorted(site.requests) == URLS
    assert not reads.gaps and all(doc.ok for doc in reads.documents.values())
    assert {doc.meta["html_source"] for doc in reads.documents.values()} == {"http_stand_in"}
    assert cache.written == []  # it can hold less than the page
    assert standing_in.get() is None


async def test_a_page_plain_http_cannot_read_is_rendered(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(403, html="<p>No</p>"))
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        reads = await read_pages(engine, URLS[:1], 5.0)
    assert len(site.renders) == 1 and reads.documents[URLS[0]].tier == "browser"


@pytest.mark.parametrize(
    "html",
    [
        "<html><body><main>Loading</main></body></html>",
        SHELL,
    ],
    ids=["thin", "scripted"],
)
async def test_a_plain_page_without_its_text_is_rendered(
    monkeypatch: pytest.MonkeyPatch, html: str
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=html))
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        reads = await read_pages(engine, URLS[:1], 5.0)
    assert site.requests == URLS[:1] and len(site.renders) == 1
    assert reads.documents[URLS[0]].tier == "browser"


class _Busy(BaseHTTPRequestHandler):
    """Answers `html` after `answer_s`, and counts how many requests it answers at once."""

    lock, running, most, asked = Lock(), 0, 0, 0
    status, html, answer_s = 200, ARTICLE, 0.0

    def do_GET(self) -> None:
        busy = _Busy
        with busy.lock:
            busy.running, busy.asked = busy.running + 1, busy.asked + 1
            busy.most = max(busy.most, busy.running)
        time.sleep(busy.answer_s)
        with busy.lock:
            busy.running -= 1
        body = busy.html.encode()
        self.send_response(busy.status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


class OneHost:
    """Pages of one local host, read through the real engine and host gate. Chrome is played:
    its navigation takes a start of the host like any other, then the page draws for a second."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, spacing_s: float, *, render_after_s: float = 0.8
    ) -> None:
        _Busy.running = _Busy.most = _Busy.asked = 0
        monkeypatch.setattr(_Busy, "status", 200)
        monkeypatch.setattr(_Busy, "html", ARTICLE)
        self.renders: list[str] = []
        self.settings = Settings(
            http_first={"enabled": True},
            evidence={"render_after_s": render_after_s},
            policy_defaults={
                "default_min_interval_s": spacing_s,
                "default_jitter_s": 0,
                "allow_private_hosts": True,
            },
        )
        self.gate = PolicyGate(self.settings)

        async def browser(
            reader: BrowserReader, url: str, *_: object, **__: object
        ) -> ScrapeResult:
            async with network_slot(self.gate, url) as lease:
                await lease.acknowledge()
                self.renders.append(url)
                await asyncio.sleep(0.1)
            await asyncio.sleep(1.0)
            return ScrapeResult(browser_document(url))

        monkeypatch.setattr(BrowserReader, "read", browser)


async def _timed(
    engine: Engine, urls: list[str], seconds: float, *, dated: bool = False
) -> tuple[int, float]:
    started = time.monotonic()
    reads = await read_pages(engine, urls, seconds, verify_dates=dated)
    return sum(document.ok for document in reads.documents.values()), time.monotonic() - started


@pytest.mark.parametrize(
    ("status", "html"), [(200, SHELL), (403, "<p>No</p>")], ids=["scripted", "refused"]
)
async def test_pages_of_one_host_that_need_chrome_are_read_as_soon_as_without_plain_requests(
    monkeypatch: pytest.MonkeyPatch, status: int, html: str
) -> None:
    host = OneHost(monkeypatch, 0.5)
    monkeypatch.setattr(_Busy, "status", status)
    monkeypatch.setattr(_Busy, "html", html)
    with serve_loopback(_Busy) as port:
        urls = [f"http://localhost:{port}/{number}" for number in range(5)]
        async with Engine(host.settings, gate=host.gate, passes=None) as engine:
            # A search with a time window renders all its pages at once, as every search did.
            before = await _timed(engine, urls, 10.0, dated=True)
            asked = _Busy.asked
            await asyncio.sleep(0.6)
            after = await _timed(engine, urls, 10.0)
    assert before[0] == after[0] == 5 and len(host.renders) == 10
    assert after[1] < before[1] + 1.0, (before, after)
    assert _Busy.asked == asked  # no start of the host went to a plain request


async def test_a_host_whose_last_plain_reading_passed_is_asked_for_all_its_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = OneHost(monkeypatch, 0, render_after_s=5)
    monkeypatch.setattr(_Busy, "answer_s", 0.15)
    with serve_loopback(_Busy) as port:
        urls = [f"http://localhost:{port}/{number}" for number in range(6)]
        async with Engine(host.settings, gate=host.gate, passes=None) as engine:
            assert (await _timed(engine, urls[:1], 5.0))[0] == 1  # alone, so it is asked
            assert (await _timed(engine, urls[1:], 5.0))[0] == 5
    assert host.renders == [] and _Busy.asked == 6 and _Busy.most <= 2


async def test_one_failed_plain_reading_sends_the_hosts_other_pages_to_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = OneHost(monkeypatch, 0.3, render_after_s=5)
    with serve_loopback(_Busy) as port:
        urls = [f"http://localhost:{port}/{number}" for number in range(6)]
        async with Engine(host.settings, gate=host.gate, passes=None) as engine:
            await _timed(engine, urls[:1], 5.0)
            monkeypatch.setattr(_Busy, "html", SHELL)
            assert (await _timed(engine, urls[1:], 8.0))[0] == 5
            assert _Busy.asked == 2 and sorted(host.renders) == urls[1:]
            assert (await _timed(engine, urls[1:], 8.0))[0] == 5
    assert _Busy.asked == 2  # and the next search asks none


async def test_a_slow_plain_answer_does_not_wait_for_the_render_beside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.hold = asyncio.Event()  # Chrome never finishes the page
    beside = Settings(http_first={"enabled": True}, evidence={"render_after_s": 0})
    async with Engine(beside, gate=SchemeGate(), passes=None) as engine:
        reads = await asyncio.wait_for(read_pages(engine, URLS[:1], 5.0), 2)
    assert reads.documents[URLS[0]].tier == "direct"
    assert "render cancelled" in site.events


async def test_a_time_window_still_renders_its_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(monkeypatch)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        reads = await read_pages(engine, URLS[:1], 5.0, verify_dates=True)
    assert len(site.renders) == 1 and reads.documents[URLS[0]].tier == "browser"


async def test_a_date_check_asks_every_page_of_a_host_over_plain_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published = '<meta property="article:published_time" content="2026-12-20T10:00:00Z">'
    dated = ARTICLE.replace("<head>", "<head>" + published)
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=dated))
    urls = [f"{HOST}/{number}" for number in range(3)]
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        token = checking_page_date.set(True)
        try:
            await read_pages(engine, urls, 5.0, verify_dates=True)
        finally:
            checking_page_date.reset(token)
    assert len(site.requests) == 3 and site.renders == []


async def test_the_search_deadline_ends_a_page_with_neither_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(403, html="<p>No</p>"))
    site.hold = asyncio.Event()
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        reads = await asyncio.wait_for(read_pages(engine, URLS[:1], 0.8), 2.5)
    assert URLS[0] in reads.gaps and URLS[0] in reads.date_gaps


async def test_each_page_ends_with_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []

    class Reader:
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            slot = standing_in.get()
            assert slot is not None
            seen.append(slot.deadline)
            raise TimeoutError

    now = asyncio.get_running_loop().time()
    await read_pages(Reader(), URLS, 5.0)  # type: ignore[arg-type]
    assert len(seen) == 2 and len(set(seen)) == 1 and now + 5 <= seen[0] < now + 5.5
