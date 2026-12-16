"""Chromium redirect and popup navigations through a fixture-only HTTP proxy."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from evals.capability import capture
from evals.capability.capture_routes import Routes
from evals.capability.network import Network, Page, Rules
from tests.support.platform import WINDOWS

from hearth.engine.browser.chrome import discover_chrome

pytestmark = pytest.mark.browser

HTML = b"""<p>local fixture</p><script src="/one"></script><script src="/two"></script>
<script>window.open('http://popup.example/popup');</script><img src="/wait">"""

# The fake clock paces the capture, but the held image and the network-idle settle are real
# time. A loaded machine can take seconds to run the popup's last hop, so both budgets are wide
# and the main page's pending image keeps the capture open until that hop arrives.
SETTLE_MS = 60_000


def test_main_and_popup_redirects_wait_while_scripts_load_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 10.0
    arrivals: dict[str, float] = {}
    popup_loaded = threading.Event()

    async def advance(delay: float) -> None:
        nonlocal now
        now += delay

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            arrivals[path] = now
            redirects = {"/first": "/last", "/popup": "/landed"}
            self.send_response(302 if path in redirects else 200)
            if path in redirects:
                self.send_header("Location", redirects[path])
            self.send_header(
                "Content-Type", "text/javascript" if path in {"/one", "/two"} else "text/html"
            )
            self.end_headers()
            if path == "/last":
                self.wfile.write(HTML)
            elif path == "/landed":
                self.wfile.write(b"<script>onload=()=>location.replace('/complete')</script>")
            elif path == "/complete":
                popup_loaded.set()
            elif path == "/wait":
                popup_loaded.wait(SETTLE_MS / 1000)

        def log_message(self, format: str, *args: object) -> None:
            pass

    @contextmanager
    def proxy(rules: Rules) -> Iterator[str]:
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                thread.join()

    if WINDOWS:  # there hearth uses the installed browser and Playwright's own is not set up
        monkeypatch.setenv("CAPABILITY_CHROMIUM", str(discover_chrome(None, None)))
    monkeypatch.setattr(capture, "browser_proxy", proxy)
    monkeypatch.setattr(capture, "SETTLE_MS", SETTLE_MS)
    monkeypatch.setattr(
        capture,
        "Routes",
        lambda net, browser: Routes(net, browser, clock=lambda: now, sleep=advance),
    )
    net = Network(tmp_path, Rules((), frozenset(), default_limit=1))
    url = "http://capture.example/first"
    snap = capture.webpage(net, url, comparison=Page(url, 200, {}, b"<p>fixture</p>"))
    assert snap["status"] == 200 and snap["text"].strip() == "local fixture"
    assert arrivals["/first"] == 10 and arrivals["/last"] == 11
    assert arrivals["/one"] == arrivals["/two"] == 11
    assert arrivals["/popup"] == 11 and arrivals["/landed"] == 12
    assert arrivals["/complete"] == 13
