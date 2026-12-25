"""Hearth's own line to its Chrome carries a read, and no read is lost or held up without it."""

import asyncio
import contextlib
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import urlsplit

import pytest
from playwright.async_api import Page
from tests.support.loopback_site import serve_loopback
from tests.support.relay import Relay

from hearth.config import BrowserSettings, Settings
from hearth.engine import Engine
from hearth.engine.browser import driver, fetch, reader
from hearth.engine.snapshot import direct_line
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(sys.platform != "darwin", reason="only there Chrome opens a port"),
]

PASSAGE = "Plain words about soil and rain for the reader to find here."
LATE = "The late words arrived with the data."
# Asks for its data, and keeps asking for an address the gate refuses.
ARTICLE = f"""<main><h1>Garden notes</h1><p>{(PASSAGE + " ") * 20}</p><p id=late></p></main><script>
setInterval(() => fetch('/denied').catch(() => 0), 10);
fetch('/data').then(r => r.text()).then(text => late.textContent = text)</script>"""
RELATIONS = ("opener", "noopener")
OPTIONS = ScrapeOptions(fresh=True, browser_http=False, fallback=False, browser_recovery=False)


class Gate(PolicyGate):
    async def allows(self, url: str) -> Admission:
        return Admission(allowed="/denied" not in url, reason="Denied fixture URL")


@contextmanager
def site(
    on_ask: Callable[[str, int], None] = lambda path, visit: None,
) -> Iterator[tuple[str, list[str]]]:
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            on_ask(self.path, hits.count(self.path))
            body = (ARTICLE if self.path == "/article" else LATE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with serve_loopback(Handler) as port:
        yield f"http://127.0.0.1:{port}/article", hits


@pytest.fixture
async def routes(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[list[bool]]:
    """For each tab read, whether hearth's own line carried it."""
    taken: list[bool] = []
    opened = fetch.open_session

    async def noted(page: Page) -> Any:
        taken.append(direct_line.reaches(page))
        return await opened(page)

    monkeypatch.setattr(fetch, "open_session", noted)
    yield taken


async def read(engine: Engine, url: str) -> float:
    started = time.monotonic()
    doc = await asyncio.wait_for(engine.scrape(url, OPTIONS), 60)  # a hung read fails here
    assert doc.status == "ok", doc.error
    assert PASSAGE in doc.markdown and LATE in doc.markdown
    return time.monotonic() - started


async def test_the_line_carries_the_read(routes: list[bool]) -> None:
    with site() as (url, hits):
        async with Engine(gate=Gate()) as engine:
            await read(engine, url)
            await read(engine, url)
    assert routes[-1], "a Chrome that runs is reached directly"
    assert "/denied" not in hits


async def test_a_chrome_without_a_port_is_read_as_before(
    routes: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(endpoint: str) -> None:
        raise AssertionError("no line without a port")

    monkeypatch.setattr(driver, "open_line", never)
    settings = Settings(browser=BrowserSettings(mode="headless"))
    with site() as (url, hits):
        async with Engine(gate=Gate(), settings=settings) as engine:
            await read(engine, url)
    assert routes == [False]
    assert "/denied" not in hits


@pytest.mark.parametrize("fault", ["refused", "slow"])
async def test_a_line_that_does_not_open_holds_no_read(
    routes: list[bool], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    opening = asyncio.Event()

    async def open_line(endpoint: str) -> Any:
        if fault == "refused":
            line = await direct_line.open_line("ws://127.0.0.1:9/devtools/browser/none")
            assert line is None
            return line
        opening.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(driver, "open_line", open_line)
    with site() as (url, hits):
        async with Engine(gate=Gate()) as engine:
            await read(engine, url)
            assert await read(engine, url) < 10
    assert opening.is_set() == (fault == "slow")
    assert routes == [False, False]
    assert "/denied" not in hits


@pytest.mark.parametrize("moment", ["/article", "/data"])
async def test_a_line_cut_in_the_middle_of_a_read_loses_nothing(
    routes: list[bool], moment: str
) -> None:
    loop = asyncio.get_running_loop()
    lines: list[direct_line.DirectLine] = []

    def on_ask(path: str, visit: int) -> None:
        if path != moment or visit != 2:
            return
        # The second read waits for its page, or for the page's data: the line goes away under it.
        cut = threading.Event()
        loop.call_soon_threadsafe(lambda: (lines[0]._socket.transport.abort(), cut.set()))
        cut.wait(5)
        time.sleep(1)

    with site(on_ask) as (url, hits):
        async with Engine(gate=Gate()) as engine:
            await read(engine, url)
            opening = engine.browser_reader._chrome._line
            assert opening is not None
            line = await opening
            assert line is not None
            lines.append(line)
            assert await read(engine, url) < 15
            await read(engine, url)
    assert hits.count("/article") == 4, "the read that lost its line is read once more"
    assert routes[-3:] == [True, False, False]
    assert "/denied" not in hits


async def test_a_pop_up_is_closed_before_it_asks(
    routes: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    links = "".join(f'<a href="/popup-{rel}" target=_blank rel={rel}>more</a>' for rel in RELATIONS)
    monkeypatch.setitem(globals(), "ARTICLE", ARTICLE + links)
    tabs: list[int] = []
    read_page = reader.read_page

    async def read_then_open(opened: Any, **kwargs: Any) -> Any:
        result = await read_page(opened, **kwargs)
        for rel in RELATIONS:
            # A real click: without a gesture Chrome may refuse to open the window at all.
            await opened.page.click(f'[href="/popup-{rel}"]', timeout=5_000)
        # One let through asks for its page within a few milliseconds on this machine.
        await asyncio.sleep(1)
        tabs.append(len(opened.page.context.pages))
        return result

    with site() as (url, hits):
        async with Engine(gate=Gate()) as engine:
            await read(engine, url)
            monkeypatch.setattr(reader, "read_page", read_then_open)
            await read(engine, url)
    assert routes[-1] and tabs == [1]
    assert not [path for path in hits if path.startswith("/popup")]


@pytest.mark.parametrize("moment", ["/article", "/data"])
async def test_a_line_that_falls_silent_loses_nothing(
    routes: list[bool], monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    loop = asyncio.get_running_loop()
    relays: list[Relay] = []
    serving = contextlib.AsyncExitStack()

    async def through_relay(endpoint: str) -> Any:
        address = urlsplit(endpoint)
        assert address.port is not None
        relay = Relay(address.port)
        await serving.enter_async_context(relay.serve())
        relays.append(relay)
        return await direct_line.open_line(f"ws://127.0.0.1:{relay.port}{address.path}")

    def on_ask(path: str, visit: int) -> None:
        if path == moment and visit == 2:
            loop.call_soon_threadsafe(relays[0].silence)
            time.sleep(0.3)

    monkeypatch.setattr(driver, "open_line", through_relay)
    with site(on_ask) as (url, hits):
        async with serving, Engine(gate=Gate()) as engine:
            await read(engine, url)
            opening = engine.browser_reader._chrome._line
            assert opening is not None and await opening is not None
            assert await read(engine, url) < 20
            await read(engine, url)
    assert routes[-3:] == [True, False, False]
    assert "/denied" not in hits
