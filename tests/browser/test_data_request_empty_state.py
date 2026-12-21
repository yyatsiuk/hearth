"""An empty result is provisional while the page's own data request is in flight.

The request can go to another origin (an API host with CORS). It is observed only when the
page makes it and policy has admitted it; a read that gives up on it says so instead of
reporting the empty text as a finished page.
"""

import asyncio
import contextlib
import socket
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.support.loopback_site import serve_loopback

from conftest import PAGES
from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions

pytestmark = pytest.mark.browser

ANSWER = "Group 7013 departs from the river landing at 6 PM on Saturday."
INTRO = (
    "<p>All times here use the local time at the departure station. This page lists the trips "
    "scheduled for the next Saturday from the town center and the river landing. Visit our "
    "service desk for route maps and trip planning advice.</p>"
    "<p>There is room for six bicycles on every trip. Please make a reservation if you plan "
    "to bring your bicycle. Children younger than twelve months ride free.</p>"
)
OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, timeout_s=8)


class Api(BaseHTTPRequestHandler):
    """A second origin: valid CORS, answers after `?delay=` milliseconds."""

    def _answer(self) -> None:
        delay = int(parse_qs(urlsplit(self.path).query).get("delay", ["0"])[0])
        time.sleep(delay / 1000)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(ANSWER.encode())

    do_GET = do_POST = _answer

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def api() -> Iterator[str]:
    with serve_loopback(Api) as port:
        yield f"http://127.0.0.1:{port}"


def shell(request: str, *, script: bool = True) -> str:
    """An empty result the page's script replaces with what `request` (JS) resolves to."""
    fill = (
        f"<script>{request}.then(r => r.text()).then(v => "
        "{document.querySelector('#answer').textContent = v})</script>"
        if script
        else ""
    )
    return (
        "<title>Departures</title><main><h1>Departures on Saturday</h1>"
        f'{INTRO}<div id="answer">No results found</div></main>{fill}'
    )


def incomplete(document: Document) -> list[str]:
    return [w for w in document.diagnostics.warnings if w.startswith("incomplete:")]


async def read(path: str, *, max_s: float = 8.0, options: ScrapeOptions = OPTIONS) -> Document:
    settings = Settings(settle={"max_s": max_s}, http_first={"enabled": False})
    async with Engine(settings, passes=None) as engine:
        return await engine.scrape(path, options)


async def test_the_empty_result_waits_for_a_data_request_to_another_origin(
    fixture_server: str, api: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/cross-origin-empty", shell(f"fetch('{api}/data?delay=900')"))
    document = await read(fixture_server + "/cross-origin-empty")
    assert document.ok, document.error
    assert ANSWER in document.markdown
    assert "No results found" not in document.markdown
    assert not incomplete(document)


async def test_the_same_origin_data_request_is_still_waited_for(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/same-origin-empty", shell("fetch('/lazy-data?delay=900')"))
    document = await read(fixture_server + "/same-origin-empty")
    assert document.ok, document.error
    assert "The scroll-triggered request supplied the final chapter." in document.markdown
    assert not incomplete(document)


@pytest.mark.parametrize("origin", ["cross", "same"])
async def test_a_data_request_still_open_at_the_cap_marks_the_read_incomplete(
    fixture_server: str, api: str, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    host = api if origin == "cross" else ""
    path = "/data" if origin == "cross" else "/lazy-data"
    monkeypatch.setitem(PAGES, "/slow-api-empty", shell(f"fetch('{host}{path}?delay=6000')"))
    document = await read(fixture_server + "/slow-api-empty", max_s=1.5)
    # The reading is what the page showed; it must not pass as a finished page.
    assert "No results found" in document.markdown
    assert incomplete(document), document.diagnostics.warnings
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms < 4000


async def test_a_static_empty_page_is_neither_held_nor_marked(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/static-empty", shell("", script=False))
    document = await read(fixture_server + "/static-empty")
    assert document.ok, document.error
    assert "No results found" in document.markdown
    assert not incomplete(document)
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms < 2500


async def test_a_failed_data_request_does_not_hold_the_read(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{closed.getsockname()[1]}"
    monkeypatch.setitem(
        PAGES, "/failed-api-empty", shell(f"fetch('{dead}/data').catch(() => new Response(''))")
    )
    document = await read(fixture_server + "/failed-api-empty")
    assert document.ok, document.error
    assert not incomplete(document)
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms < 2500


@pytest.mark.parametrize(
    "request_js",
    [
        # A beacon the page POSTs and never reads is not data it is waiting for.
        "fetch('{api}/beacon?delay=6000', {{method: 'POST'}}).catch(() => null)",
        # A picture, a font or a frame is not a data request either.
        "Promise.resolve(new Response('')).then(r => {{"
        "document.body.insertAdjacentHTML('beforeend', '<img src=\"{api}/pixel?delay=6000\">');"
        "return r}})",
    ],
    ids=["post-beacon", "image"],
)
async def test_unrelated_traffic_does_not_hold_an_empty_page(
    fixture_server: str, api: str, monkeypatch: pytest.MonkeyPatch, request_js: str
) -> None:
    monkeypatch.setitem(PAGES, "/beacon-empty", shell(request_js.format(api=api)))
    document = await read(fixture_server + "/beacon-empty", max_s=4.0)
    assert document.ok, document.error
    assert not incomplete(document)
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms < 3000


async def test_cancelling_a_read_with_a_data_request_open_leaves_the_engine_usable(
    fixture_server: str, api: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PAGES, "/cancelled-empty", shell(f"fetch('{api}/data?delay=6000')"))
    async with Engine(Settings(http_first={"enabled": False}), passes=None) as engine:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(engine.scrape(fixture_server + "/cancelled-empty", OPTIONS), 1.2)
        after = await engine.scrape(fixture_server + "/article", OPTIONS)
    assert after.ok, after.error


async def test_a_schedule_with_provisional_empty_text_waits_for_the_api(
    fixture_server: str, api: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = shell(f"fetch('{api}/data?delay=950')").replace(
        "No results found", "Nothing scheduled yet."
    )
    monkeypatch.setitem(PAGES, "/schedule-empty", html)
    document = await read(fixture_server + "/schedule-empty")
    assert document.ok and ANSWER in document.markdown
    assert not incomplete(document)


async def test_only_an_unresolved_external_get_has_a_shorter_wait(
    fixture_server: str, api: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fetch with no effect on this empty page looks like its data until it finishes.
    body = shell("", script=False) + f"<script>fetch('{api}/data?delay=6000')</script>"
    monkeypatch.setitem(PAGES, "/empty-with-beacon", body)
    document = await read(fixture_server + "/empty-with-beacon")
    assert document.ok and incomplete(document)
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms < 4500
