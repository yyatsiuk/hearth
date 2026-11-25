"""The browser runs the served HTML and enforces its original response policies."""

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


@pytest.fixture
def public_page() -> Iterator[tuple[str, list[tuple[str, str]]]]:
    hits: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append((self.path, self.headers.get("User-Agent", "")))
            self.send_response(200)
            if self.path.startswith("/page"):
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", "script-src 'self'")
                if self.path == "/page-session":
                    self.send_header("Set-Cookie", "theme=paper; Path=/; HttpOnly")
                text = f"""
                    <!doctype html><title>Maintenance notes</title>
                    <link rel="stylesheet" href="/theme.css">
                    <main><h1>Maintenance notes</h1><p>Monday shift handover.</p>
                    <p class="hidden">Unpublished draft sentinel.</p><p id="reading"></p></main>
                    <script src="/reading.js"></script>
                    <script>reading.textContent='Forbidden inline sentinel.';</script>
                    <img src="http://localhost:{self.server.server_port}/denied.png">
                """
                if self.path == "/page-reload":
                    if self.headers.get("User-Agent", "").startswith("hearth/"):
                        text = '<title>Starting</title><script src="/reload.js"></script>'
                    else:
                        self.send_header("X-Fixture-Navigation", "reload")
                        text = "<main><h1>Current reading</h1><p>After the reload.</p></main>"
            elif self.path == "/reload.js":
                self.send_header("Content-Type", "text/javascript")
                text = "location.reload()"
            elif self.path == "/theme.css":
                self.send_header("Content-Type", "text/css")
                text = ".hidden { display: none }"
            elif self.path == "/reading.js":
                self.send_header("Content-Type", "text/javascript")
                text = "document.getElementById('reading').textContent='Verified shift reading.'"
            else:
                text = ""
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", hits
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(("path", "requests"), [("/page", 1), ("/page-session", 2)])
async def test_html_renders_with_original_policy_and_cookie_semantics(
    public_page: tuple[str, list[tuple[str, str]]], path: str, requests: int
) -> None:
    origin, hits = public_page
    settings = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
        ),
        policy=(HostPolicy(host="localhost", deny=True),),
    )
    async with Engine(settings, passes=None) as engine:
        result = await engine.scrape(origin + path, ScrapeOptions(browser_http=True, fresh=True))
    assert result.status == "ok" and result.tier == "browser", result.error
    assert "Verified shift reading." in result.markdown
    assert "draft sentinel" not in result.markdown and "inline sentinel" not in result.markdown
    assert not any(url == "/denied.png" for url, _ in hits)
    assert (result.meta.get("html_source") == "http_rendered") == (requests == 1)
    agents = [agent for url, agent in hits if url == path]
    assert agents[0].startswith("hearth/")
    assert len(agents) == requests


async def test_a_script_reload_fetches_current_content_without_reusing_provenance(
    public_page: tuple[str, list[tuple[str, str]]],
) -> None:
    origin, hits = public_page
    settings = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True,
            default_min_interval_s=0,
            default_jitter_s=0,
        )
    )
    async with Engine(settings, passes=None) as engine:
        read = await engine.scrape_with_artifact(
            origin + "/page-reload", ScrapeOptions(browser_http=True, fresh=True)
        )
    doc = read.document
    assert doc.status == "ok" and "After the reload." in doc.markdown
    assert doc.http_status == 200
    assert read.snapshot and read.snapshot.headers["x-fixture-navigation"] == "reload"
    assert doc.meta.get("html_source") is None
    agents = [agent for path, agent in hits if path == "/page-reload"]
    assert len(agents) == 2 and agents[0].startswith("hearth/") and "Chrome" in agents[1]
