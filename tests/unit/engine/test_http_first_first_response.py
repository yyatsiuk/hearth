"""An untrusted host's page answered from the response Chrome received (first_response.py)."""

import asyncio
import base64
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest
from playwright.async_api import CDPSession

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.browser.main_response import MainResponse, MainResponses, take_main_response
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.direct.client import RawResource
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_header
from hearth.reading.steps import decoded
from hearth.request_context import glance, request_scope
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import ARTICLE, HOST, OFF, ON, Site, trust

DECLARED = ARTICLE.replace("<head>", '<head><meta name="generator" content="rustdoc">')
REFRESHED = DECLARED.replace("<head>", '<head><meta http-equiv="refresh" content="0">')
THIN = DECLARED[: DECLARED.index("<main>")] + "<main><p>Loading</p></main></body></html>"


class Tab(Site):
    """A browser read that receives `responses` one after the other, then renders."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *responses: tuple[int, str]) -> None:
        super().__init__(monkeypatch, lambda _: httpx.Response(200, html=DECLARED))
        self.browser_html = DECLARED
        self.final_url: str | None = None
        self.headers = {"content-type": "text/html; charset=utf-8"}
        self.observed: list[Document] = []
        self.asked_for: list[bool] = []
        whole_read = BrowserReader.read

        async def opened(
            reader: BrowserReader, url: str, options: ScrapeOptions, deadline: float, **more: Any
        ) -> ScrapeResult:
            take = take_main_response.get()
            self.started.set()
            self.asked_for.append(take is not None)
            for status, html in responses if take else ():
                assert take is not None
                raw = RawResource(
                    url,
                    self.final_url or url,
                    status,
                    self.headers,
                    html.encode(),
                    datetime.now(UTC),
                )
                take(MainResponse(raw, self.observed.append))
            return await whole_read(reader, url, options, deadline, **more)

        monkeypatch.setattr(BrowserReader, "read", opened)
        self.delay = 0.6
        self.started = asyncio.Event()


async def test_a_declared_page_is_answered_from_its_first_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Tab(monkeypatch, (200, DECLARED))
    site.hold = asyncio.Event()  # the render would never end
    async with Engine(ON, gate=SchemeGate()) as engine:
        document = await engine.scrape(HOST + "/guide", ScrapeOptions(fresh=True))
        assert document.ok and "drains the queue" in document.markdown
        assert document.meta["html_source"] == "browser_response"
        assert site.renders == [HOST + "/guide"] and "rendered" not in site.events
        assert "render" in decoded(document.meta)
        await engine.http_first.drain()
        # The tab was closed, the host's pacing told, and one plain request compared.
        assert "page closed" in site.events and len(site.observed) == 1
        assert site.requests == [HOST + "/guide"]
        assert (await engine.http_first.store.get(HOST)).streak == 1
    header = render_header(document)
    assert "via browser, page not rendered" in header
    assert "Read from the HTML the site sent to Chrome, not rendered" in header
    assert "plain HTTP" not in header


async def test_a_trusted_host_s_page_with_a_drawing_is_rendered_and_leaves_trust_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn = DECLARED.replace("<main>", '<main><img src="_images/harbour.svg" alt="">')
    assert drawn != DECLARED
    site = Tab(monkeypatch)
    async with Engine(ON, gate=SchemeGate()) as engine:
        await trust(engine)
        site.serve = lambda _: httpx.Response(200, html=drawn)
        document = await engine.scrape(HOST + "/map", ScrapeOptions(fresh=True))
        assert document.tier == "browser" and site.renders == [HOST + "/map"]
        assert (await engine.http_first.store.get(HOST)).trusted


async def test_three_such_reads_earn_the_host_its_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Tab(monkeypatch, (200, DECLARED))
    async with Engine(ON, gate=SchemeGate()) as engine:
        for path in ("/a", "/b", "/c"):
            await engine.scrape(HOST + path, ScrapeOptions(fresh=True))
            await engine.http_first.drain()
        assert (await engine.http_first.store.get(HOST)).trusted
        fourth = await engine.scrape(HOST + "/d", ScrapeOptions(fresh=True))
    assert fourth.meta["html_source"] == "http_first" and len(site.renders) == 3


@pytest.mark.parametrize(
    ("status", "html", "headers", "final_url"),
    [
        (200, ARTICLE, {}, None),  # names no system
        (200, THIN, {}, None),
        (
            200,
            DECLARED.replace("<head>", '<head><meta http-equiv="refresh" content="0">'),
            {},
            None,
        ),
        (200, DECLARED, {"refresh": "0;url=/next"}, None),
        (200, DECLARED, {"cf-mitigated": "challenge"}, None),
        (403, DECLARED, {}, None),
        (200, DECLARED, {}, "https://login.example-forum.com/start"),
    ],
)
async def test_any_other_response_leaves_the_page_to_chrome(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    html: str,
    headers: dict[str, str],
    final_url: str | None,
) -> None:
    site = Tab(monkeypatch, (status, html))
    site.headers |= headers
    site.final_url = final_url
    async with Engine(ON, gate=SchemeGate()) as engine:
        document = await engine.scrape(HOST + "/guide", ScrapeOptions(fresh=True))
        await engine.http_first.drain()
    assert document.tier == "browser" and "html_source" not in document.meta
    assert site.events[:2] == ["render", "rendered"] and not site.observed
    assert len(site.requests) == 1  # the comparison, as before


async def test_the_page_after_a_check_page_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    Tab(monkeypatch, (200, "<title>One moment</title>"), (200, DECLARED))
    async with Engine(ON, gate=SchemeGate()) as engine:
        document = await engine.scrape(HOST + "/guide", ScrapeOptions(fresh=True))
    assert document.meta["html_source"] == "browser_response"


@pytest.mark.parametrize(
    ("settings", "options"),
    [
        (OFF, {}),
        (ON, {"browser_http": False}),
        (ON, {"wait_for": "main"}),
        (ON, {"screenshots": True}),
    ],
)
async def test_a_read_that_must_be_rendered_is(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, options: dict[str, Any]
) -> None:
    site = Tab(monkeypatch, (200, DECLARED))
    async with Engine(settings, gate=SchemeGate()) as engine:
        document = await engine.scrape(HOST + "/guide", ScrapeOptions(fresh=True, **options))
    assert document.tier == "browser" and site.asked_for == [False]


async def test_glances_and_crawls_are_rendered(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Tab(monkeypatch, (200, DECLARED))
    async with Engine(ON, gate=SchemeGate()) as engine:
        with glance():
            await engine.scrape(HOST + "/a", ScrapeOptions(fresh=True))
        with request_scope("crawl"):
            await engine.scrape(HOST + "/b", ScrapeOptions(fresh=True))
    assert site.asked_for == [False, False]


async def test_a_page_of_a_batch_is_answered_from_its_first_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Tab(monkeypatch, (200, DECLARED))
    async with Engine(ON, gate=SchemeGate()) as engine:
        with request_scope("batch"):
            document = await engine.scrape(HOST + "/guide", ScrapeOptions(fresh=True))
    assert document.meta["html_source"] == "browser_response"


async def test_the_reading_is_cached_and_not_reused_where_a_render_is_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Tab(monkeypatch, (200, DECLARED))
    async with Engine(ON, gate=SchemeGate()) as engine:
        first = await engine.scrape(HOST + "/guide", ScrapeOptions())
        await engine.http_first.drain()
        options = ScrapeOptions()
        assert await engine.http_first.can_reuse(first, options)
        for asked in ({"browser_http": False}, {"wait_for": "main"}):
            assert not await engine.http_first.can_reuse(first, ScrapeOptions(**asked))
        again = await engine.scrape(HOST + "/guide", options)
    assert again.cached and len(site.renders) == 1


async def test_a_caller_that_goes_away_leaves_nothing_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Tab(monkeypatch)
    site.hold = asyncio.Event()
    async with Engine(ON, gate=SchemeGate()) as engine:
        reading = asyncio.create_task(engine.scrape(HOST + "/guide", ScrapeOptions(fresh=True)))
        await asyncio.wait_for(site.started.wait(), 5)
        await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert site.events[-1] == "page closed" and not site.requests


class Session:
    """The DevTools events of one tab, and the bytes Chrome keeps."""

    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply, self.handlers, self.sent = reply, dict[str, Any](), list[str]()

    def on(self, name: str, handler: Any) -> None:
        self.handlers[name] = handler

    async def send(self, name: str, parameters: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(parameters["requestId"])
        return self.reply


async def watched(
    session: Session, *documents: dict[str, Any], sound: bool = True, url: str = HOST + "/guide"
) -> list[MainResponse]:
    taken: list[MainResponse] = []
    tasks: set[asyncio.Task[None]] = set()
    MainResponses(
        cast(CDPSession, session),
        "main",
        url,
        taken.append,
        sound=lambda: sound,
        observe=lambda _: None,
        tasks=tasks,
    )
    for number, document in enumerate(documents):
        response = {
            "url": HOST + "/guide",
            "status": 200,
            "headers": {
                "Content-Type": "text/html; charset=windows-1251",
                "Content-Encoding": "br",
            },
        }
        event = {"type": "Document", "frameId": "main", "requestId": str(number)}
        event |= {"response": response | document.pop("response", {})} | document
        session.handlers["Network.responseReceived"](event)
        session.handlers["Network.loadingFinished"]({"requestId": str(number)})
    await asyncio.gather(*tasks)
    return taken


async def test_chrome_gives_decoded_text_and_its_bytes_say_so() -> None:
    taken = await watched(
        Session({"body": "Гавань", "base64Encoded": False}), {}, url=HOST + "/guide#one"
    )
    raw = taken[0].raw
    assert raw.body == "Гавань".encode()
    assert raw.headers == {"content-type": "text/html; charset=utf-8"}
    assert raw.final_url == HOST + "/guide#one"


async def test_bytes_chrome_could_not_decode_keep_their_charset() -> None:
    body = "Гавань".encode("cp1251")
    session = Session({"body": base64.b64encode(body).decode(), "base64Encoded": True})
    raw = (await watched(session, {}))[0].raw
    assert raw.body == body and raw.headers["content-type"].endswith("windows-1251")


async def test_only_a_whole_answer_of_the_page_itself_is_handed_on() -> None:
    session = Session({"body": "x", "base64Encoded": False})
    others = ({"type": "Script"}, {"frameId": "child"}, {"response": {"status": 403}})
    assert not await watched(session, *others) and not session.sent
    assert not await watched(session, {}, sound=False)  # an address the policy refused
