"""Requests a page starts outside its own tab must not reach a server.

Hearth's DevTools pause covers the page it reads. A pop-up is another target, so only the
Playwright context check in `BrowserFetch._admit` stops its first request. Where hearth has its
own line to Chrome, that closes the pop-up instead (test_direct_line.py).
"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from typing import Any
from unittest.mock import AsyncMock

import pytest
from tests.support.loopback_site import serve_loopback

from hearth.engine import Engine
from hearth.engine.browser import driver, reader
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission

pytestmark = pytest.mark.browser

PASSAGE = "Plain words about soil and rain for the reader to find here."
ARTICLE = "<main><h1>Garden notes</h1><p>" + (PASSAGE + " ") * 20 + "</p></main>"
OPTIONS = ScrapeOptions(fresh=True, browser_http=False, fallback=False, browser_recovery=False)


class Gate(PolicyGate):
    async def allows(self, url: str) -> Admission:
        return Admission(allowed="/denied" not in url, reason="Denied fixture URL")


@contextmanager
def site(body: str) -> Iterator[tuple[str, list[str]]]:
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            content = (ARTICLE + body if self.path == "/article" else "ok").encode()
            content = content.replace(b"PORT", str(self.server.server_port).encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with serve_loopback(Handler) as port:
        yield f"http://127.0.0.1:{port}", hits


async def test_popup_requests_never_arrive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(driver, "open_line", AsyncMock(return_value=None))
    paths = ("/popup-allowed", "/denied-popup")
    opened_popups: list[str] = []
    read_page = reader.read_page

    async def read_then_open(opened: Any, **kwargs: Any) -> Any:
        result = await read_page(opened, **kwargs)
        for path in paths:
            # A real click: without a gesture Chrome may refuse to open the window at all.
            # Waiting for the request to fail or finish leaves nothing still on its way.
            settled: asyncio.Future[str] = asyncio.get_running_loop().create_future()

            def ended(request: Any, path: str = path, settled: Any = settled) -> None:
                if request.url.endswith(path) and not settled.done():
                    settled.set_result(request.url)

            context = opened.page.context
            context.on("requestfailed", ended)
            context.on("requestfinished", ended)
            async with opened.page.expect_popup(timeout=5_000):
                await opened.page.click(f'[data-open="{path}"]', timeout=5_000)
            opened_popups.append(await asyncio.wait_for(settled, 5))
        return result

    monkeypatch.setattr(reader, "read_page", read_then_open)
    buttons = "".join(
        f'<button data-open="{path}" onclick="window.open(this.dataset.open)">more</button>'
        for path in paths
    )
    with site(buttons) as (root, hits):
        async with Engine(gate=Gate()) as engine:
            doc = await engine.scrape(root + "/article", OPTIONS)
    assert doc.status == "ok", doc.error
    assert PASSAGE in doc.markdown
    assert [url.removeprefix(root) for url in opened_popups] == list(paths)
    assert not set(paths) & set(hits), hits


async def test_denied_socket_and_frame_first_requests_never_arrive() -> None:
    # The allowed socket opens only after the denied one has closed, and the page waits for it.
    body = (
        '<iframe src="http://localhost:PORT/frame-allowed"></iframe>'
        '<iframe src="http://localhost:PORT/denied-frame"></iframe>'
        "<script>const open = path => new WebSocket('ws://' + location.host + path);"
        "open('/denied-socket').onclose = () => {"
        "open('/socket-allowed').onclose = () => document.body.append("
        "Object.assign(document.createElement('p'), {id: 'done', textContent: 'done'}))}</script>"
    )
    with site(body) as (root, hits):
        async with Engine(gate=Gate()) as engine:
            doc = await engine.scrape(
                root + "/article", OPTIONS.model_copy(update={"wait_for": "#done"})
            )
    assert doc.status == "ok", doc.error
    assert PASSAGE in doc.markdown
    assert {"/frame-allowed", "/socket-allowed"} <= set(hits), hits
    assert not {"/denied-frame", "/denied-socket"} & set(hits), hits
