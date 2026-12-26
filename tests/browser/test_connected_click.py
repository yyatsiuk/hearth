"""A Cloudflare checkbox is clicked in the person's own Chrome, automatically.

The fixture page is a Cloudflare-shaped check: the title "Just a moment...", a
challenges.cloudflare.com frame holding a checkbox, and a script that reloads the page
when the frame reports the click. No setting is written: the default clicks. The extension
clicks the checkbox with a trusted mouse event; the reloaded page is the product.
"""

import asyncio
import contextlib
import os
import tempfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar

import pytest
from tests.browser.test_connected_read import browser_driver, cli_read, wait_connected
from tests.support.auth_proxy import tls_fixture
from tests.support.connected_update import stop_fixture_daemon
from tests.support.platform import need_fixture_chrome, needs_connected_browser

from hearth.config.daemon_paths import paths
from hearth.connected_browser import clicks
from hearth.connected_browser.install import install
from hearth.daemon.lifecycle import ensure_running

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]

PRODUCT = (
    "<!doctype html><title>Fixture product</title><main><h1>Fixture product</h1>"
    "<p>The weighted base is 1.2 kg and ships in two days.</p></main>"
)
CHECK = (
    "<!doctype html><title>Just a moment...</title><main><h1>Just a moment...</h1>"
    "<p>Verify you are human</p>"
    '<iframe src="https://challenges.cloudflare.com:{port}/widget" width="300" '
    'height="65"></iframe></main><script>'
    # A page's own JavaScript must not be able to hide the frame from the extension.
    "Document.prototype.querySelectorAll = () => [];"
    'addEventListener("message", event => {{'
    'if (event.data === "passed") location.reload(); }});</script>'
)
WIDGET = (
    '<!doctype html><title>Widget</title><body style="margin:0">'
    '<input type="checkbox" id="cf-chl-widget" '
    'style="position:absolute;left:10px;top:20px;width:24px;height:24px">'
    '<script>document.getElementById("cf-chl-widget").addEventListener("click", () => {'
    'fetch("/clicked").then(() => parent.postMessage("passed", "*"));});</script></body>'
)


class State:
    passed: ClassVar[bool] = False
    clicks: ClassVar[int] = 0


class Site(BaseHTTPRequestHandler):
    widget_port: ClassVar[int] = 0

    def do_GET(self) -> None:
        headers: dict[str, str] = {"Content-Type": "text/html; charset=utf-8"}
        if self.path == "/products/owner" and not State.passed:
            status, body = 403, CHECK.format(port=self.widget_port)
            headers["cf-mitigated"] = "challenge"
        elif self.path == "/products/owner":
            status, body = 200, PRODUCT
        else:
            status, body = 200, "<title>Fixture</title>"
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


class Widget(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/clicked":
            State.passed = True
            State.clicks += 1
            body = "ok"
        else:
            body = WIDGET
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def site(tmp_path: Path) -> Iterator[str]:
    State.passed = False
    State.clicks = 0
    context, _ = tls_fixture(tmp_path, hosts=("challenges.cloudflare.com",))
    widget = ThreadingHTTPServer(("127.0.0.1", 0), Widget)
    widget.socket = context.wrap_socket(widget.socket, server_side=True)
    Site.widget_port = widget.server_port
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threads = [Thread(target=s.serve_forever, daemon=True) for s in (widget, server)]
    for thread in threads:
        thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        for s in (server, widget):
            s.shutdown()
            s.server_close()
        for thread in threads:
            thread.join()


async def test_a_cloudflare_checkbox_is_clicked_in_the_persons_chrome(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hck-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        monkeypatch.setenv("HEARTH_HOME", str(root / "hearth"))
        profile = root / f"chrome-{root.name}"
        profile.mkdir(mode=0o700)
        (root / "hearth").mkdir(mode=0o700)
        monkeypatch.setenv("HEARTH_CONNECTED_TEST_CHALLENGE", "1")
        extension = install(paths(), profile)
        await ensure_running()
        try:
            async with browser_driver(extension, profile, site) as driver:
                await driver.command("grant")
                await driver.command("connect")
                await wait_connected()
                document = await cli_read(site + "/products/owner", connected=True)
                assert State.clicks == 1, document.model_dump_json()[:800]
                assert document.ok and "weighted base" in document.markdown
                counted = clicks.counted(paths().home / clicks.FILE)
                assert (counted.total, counted.opened) == (1, 1)
        finally:
            await stop_fixture_daemon()
