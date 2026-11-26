"""A car read never retries a protected original or uses generic cache and pass state."""

import asyncio
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
from tests.support.engine_defaults import NullCache

from hearth.cars.service import wall_status
from hearth.config import HostPolicy, Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions
from hearth.request_context import original_public

pytestmark = pytest.mark.browser


@pytest.fixture
def car_site() -> Iterator[tuple[str, list[str]]]:
    started: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            started.append(path)
            if path in {"/redirect-denied", "/redirect-ok"}:
                self.send_response(302)
                host = "127.0.0.1" if path == "/redirect-denied" else "localhost"
                self.send_header("Location", f"http://{host}:{self.server.server_port}/landing")
                self.end_headers()
                return
            status = {"/forbidden": 403, "/limited": 429}.get(path, 200)
            body = (
                "<title>Verification failed</title><main><p>Verify you are human.</p></main>"
                "<script>fetch('/must-not-post', {method: 'POST'}).catch(() => {});"
                "setTimeout(() => location.reload(), 250);</script>"
                if path == "/wall"
                else "<title>Vehicle</title><main><h1>Fixture vehicle</h1>"
                + "<p>Public listing details and vehicle measurements.</p>" * 20
                + "</main>"
            ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            started.append(self.path)
            self.send_response(400)
            self.end_headers()

        def log_message(self, _format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://localhost:{server.server_port}", started
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize(("path", "code"), [("/forbidden", 403), ("/limited", 429), ("/wall", 200)])
async def test_original_uses_one_main_request(
    car_site: tuple[str, list[str]], path: str, code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, started = car_site
    cache = NullCache()
    cache_get = AsyncMock(wraps=cache.get)
    monkeypatch.setattr(cache, "get", cache_get)
    async with Engine(Settings(), cache=cache) as engine:
        pass_apply = AsyncMock()
        fallback = AsyncMock()
        monkeypatch.setattr(engine.passes, "apply", pass_apply)
        monkeypatch.setattr(engine._fallback, "recover", fallback)
        with original_public(lambda url: url.startswith(base)):
            document = await engine.scrape(base + path)
        assert document.http_status == code
        assert wall_status(document) == "refused"
        assert not document.cached
        assert started.count(path) == 1
        assert "/must-not-post" not in started
        cache_get.assert_not_awaited()
        pass_apply.assert_not_awaited()
        fallback.assert_not_awaited()


async def test_redirect_admission_is_scoped_to_cars(car_site: tuple[str, list[str]]) -> None:
    base, started = car_site
    settings = Settings(policy=(HostPolicy(host="127.0.0.1", deny=True),))
    async with Engine(settings, cache=NullCache()) as engine:

        async def car(path: str) -> str:
            with original_public(lambda _: True):  # Publisher scope allows it; machine policy wins.
                return (await engine.scrape(base + path)).status

        denied, ordinary = await asyncio.gather(
            car("/redirect-denied"),
            engine.scrape(base + "/plain", ScrapeOptions(browser_recovery=False, fallback=False)),
        )
        assert denied == "error"
        assert ordinary.ok
        assert started.count("/landing") == 0
        assert await car("/redirect-ok") == "ok"
        assert started.count("/landing") == 1
