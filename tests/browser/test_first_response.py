"""A page that says its first response is whole is answered before Chrome has finished it."""

import contextlib
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler

import pytest
from tests.support.loopback_site import serve_loopback
from tests.support.platform import SLOW_MACHINE

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser

TEXT = "<h1>Гавань</h1>" + (
    "<p>The harbour master writes down every arrival before the gates are opened.</p>" * 8
)
# Its style sheet takes as long as a slow page's; the text is all in the markup.
WHOLE = (
    '<!doctype html><html><head><meta charset="windows-1251"><title>Harbour</title>{system}'
    f'<link rel="stylesheet" href="/slow.css"></head><body><main>{TEXT}</main></body></html>'
)
SLOW_S = 3.0
asked: Counter[str] = Counter()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        asked[self.path] += 1
        if self.path == "/slow.css":
            time.sleep(SLOW_S)
        system = '<meta name="generator" content="rustdoc">' if self.path == "/whole" else ""
        page = WHOLE.format(system=system).encode("windows-1251")
        found = self.path in {"/whole", "/other"}
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.send_response(200 if found else 404)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page) if found else 0))
            self.end_headers()
            self.wfile.write(page if found else b"")

    def log_message(self, format: str, *args: object) -> None:
        pass


async def test_a_whole_first_response_is_the_reply_and_its_tab_closes() -> None:
    asked.clear()
    with serve_loopback(Handler) as port:
        root = f"http://127.0.0.1:{port}"
        async with Engine(Settings()) as engine:
            other = await engine.scrape(root + "/other", ScrapeOptions(fresh=True))
            await engine.http_first.drain()
            started = time.monotonic()
            whole = await engine.scrape(root + "/whole", ScrapeOptions(fresh=True))
            elapsed = time.monotonic() - started
            await engine.http_first.drain()
            assert not engine.browser._unsafe
    assert other.tier == "browser" and "html_source" not in other.meta
    assert whole.meta["html_source"] == "browser_response"
    assert whole.markdown == other.markdown and "# Гавань" in whole.markdown
    assert elapsed < SLOW_S * SLOW_MACHINE
    # Chrome's own request and the comparison's, as for any other page.
    assert asked["/whole"] == asked["/other"] == 2
