"""Only synthetic local pages; no third-party captured content in the repository."""

import contextlib
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.support.pdf_builder import PdfBuilder


def fixture_pdf() -> bytes:
    """The one-page paper the fixture server serves at /paper.pdf."""
    return PdfBuilder().page().text(72, 72, "Fixture paper with real selectable text.").build()


@pytest.fixture(autouse=True)
def isolated_engine_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    # Local synthetic servers explicitly opt in to private networking through real policy.
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS", "true")
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__DEFAULT_MIN_INTERVAL_S", "0")
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__DEFAULT_JITTER_S", "0")


ARTICLE = """<!doctype html><html lang="en"><head><title>Fixture article</title>
<meta name="description" content="A synthetic article"></head><body>
<nav><a href="/menu">Navigation noise</a></nav><main><h1>Fixture article</h1>
<p>This article explains how the reader preserves useful content from the rendered page.</p>
<h2>Example</h2><pre><code class="language-python">x = 1
  y = 2
</code></pre><table><tr><th>Name</th><th>Value</th></tr><tr><td>alpha</td><td>42</td></tr></table>
<details><summary>More</summary><p>A hidden detail survives.</p></details>
<section role="tabpanel" style="display:none">A hidden tab survives.</section>
<a href="/next?utm_source=fixture">Next page</a></main>
<footer>Footer noise</footer></body></html>"""

PAGES = {
    "/article": ARTICLE,
    "/delayed": """<title>Delayed</title><main><p>Loading</p></main><script>
setTimeout(() => document.querySelector('main').innerHTML =
'<h1>Delayed article</h1><p>Inserted after one second.</p>', 1000)</script>""",
    "/spa": """<title>SPA</title><div id="app"></div><script>
requestAnimationFrame(() => document.querySelector('#app').innerHTML =
'<main><h1>Client rendered</h1><p>The application is ready.</p></main>')</script>""",
    "/scroll": """<title>Scroll</title><main style="height:2000px"><h1>Scroll page</h1></main>
<script>addEventListener('scroll', () => {if (!document.querySelector('#lazy')) {
let p=document.createElement('p');p.id='lazy';p.innerText='Lazy content arrived.';
document.querySelector('main').append(p)}}, {once:true})</script>""",
    "/scroll-reveal": """<title>Scroll reveal</title><main style="height:3500px">
<h1>Visible story</h1><section id="story" style="margin-top:900px;opacity:0">
<p>The story becomes visible during scrolling, then hides again when returning to the top.
It must remain readable because the browser actually observed it.</p></section>
<section style="opacity:0"><p>A permanently invisible paragraph should never appear in the
document even when the browser scrolls through the surrounding article.</p></section></main>
<script>addEventListener('scroll', () => {document.querySelector('#story').style.opacity =
scrollY > 500 && scrollY < 2000 ? '1' : '0'})</script>""",
    "/shadow": """<title>Shadow</title><main><h1>Shadow page</h1><div id="host"></div></main>
<script>document.querySelector('#host').attachShadow({mode:'open'}).innerHTML=
'<p>Shadow content survives.</p>'</script>""",
    "/frame": '<title>Frame</title><main><h1>Parent</h1><iframe src="/child"></iframe></main>',
    "/child": "<p>Iframe content survives.</p>",
    "/diagram": """<title>Diagrams</title><main><h1>Architecture</h1>
<p>The request path is drawn below, followed by the deployment flow image.</p>
<svg width="320" height="160"><rect width="320" height="160" fill="#eee"/>
<text x="10" y="30">Client</text><text x="110" y="30">Gateway</text>
<text x="210" y="30">Service</text><text x="110" y="120">Database</text></svg>
<svg width="16" height="16"><text x="0" y="12">x</text></svg>
<p>Deployment proceeds in three stages.</p>
<img src="/flow.svg" alt="" width="300" height="120"></main>""",
    "/renavigate": "<title>Redirecting</title><script>"
    'setTimeout(() => location.assign("/article"), 200)</script>',
}


class FixtureHandler(BaseHTTPRequestHandler):
    hits: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        self.hits.append(path)
        if path == "/lazy-data":
            delay_ms = int(parse_qs(urlsplit(self.path).query).get("delay", ["1200"])[0])
            time.sleep(delay_ms / 1000)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            with contextlib.suppress(BrokenPipeError):
                self.wfile.write(b"The scroll-triggered request supplied the final chapter.")
            return
        if path in {"/cross-frame", "/cross-child", "/deep"}:
            if path == "/cross-frame":
                body = (
                    '<h1>Root article</h1><iframe src="http://localhost:'
                    f'{self.server.server_port}/cross-child"></iframe>'
                )
            elif path == "/deep":
                body = "<div>" * 200 + "Deep content" + "</div>" * 200
            else:
                body = (
                    "<h2>Cross-site child</h2><p>Child public content.</p>"
                    '<a href="/child-link">Child link</a><script>'
                    'fetch("/denied").catch(() => {});'
                    'fetch("/cross-redirect").catch(() => {});</script>'
                )
                body += (
                    '<script>new WebSocket("ws://" + location.host + "/denied-ws");'
                    'new Worker("/worker.js");</script>'
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())
            return
        if path == "/cross-redirect":
            self.send_response(302)
            self.send_header("Location", "/denied-redirect")
            self.end_headers()
            return
        if path == "/worker.js":
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.end_headers()
            self.wfile.write(
                b'fetch("/worker-public"); fetch("/denied-worker").catch(() => {});'
                b'fetch("/worker-redirect").catch(() => {});'
            )
            return
        if path == "/worker-redirect":
            self.send_response(302)
            self.send_header("Location", "/denied-worker-redirect")
            self.end_headers()
            return
        if path.startswith("/empty/"):
            self.send_response(int(path.rsplit("/", 1)[1]))
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in {"/paper.pdf", "/download", "/retry.pdf"}:
            if path == "/retry.pdf" and self.headers.get("User-Agent", "").startswith("hearth/"):
                self.send_response(403)
                self.end_headers()
                return
            body = fixture_pdf()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/raw.txt":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Raw text preserves\n  exact spacing.\n")
            return
        if path == "/challenge":
            self.send_response(403)
            self.send_header("Content-Type", "text/html")
            self.send_header("cf-mitigated", "challenge")
            self.end_headers()
            self.wfile.write(b"<title>Just a moment...</title><p>Checking your browser</p>")
            return
        if path == "/slow":
            time.sleep(0.5)
        if path == "/flow.svg":
            svg = (
                b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="120">'
                b"<text>Build</text><text>Test</text><text>Release</text></svg>"
            )
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(svg)))
            self.end_headers()
            self.wfile.write(svg)
            return
        if path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/article")
            self.end_headers()
            return
        body = (
            ARTICLE if path == "/misleading.txt" else PAGES.get(path, "<h1>Missing</h1>")
        ).encode()
        self.send_response(200 if path in PAGES or path == "/misleading.txt" else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError):
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="session")
def fixture_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()
