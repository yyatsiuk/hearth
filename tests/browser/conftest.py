"""Only synthetic local pages; no third-party captured content in the repository."""

import contextlib
import os
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.support.connected_chrome_observer import ChromeTrace
from tests.support.connected_chrome_sweep import sweep
from tests.support.connected_trace import (  # noqa: F401 - registered by pytest
    connected_trace,
    pytest_runtest_makereport,
)
from tests.support.loopback_site import serve_loopback
from tests.support.pdf_builder import PdfBuilder
from tests.support.screenless_chrome import screenless_chrome

from hearth.engine.browser import driver
from hearth.engine.challenge import browser as recovery_browser


@pytest.fixture(scope="session", autouse=True)
def sweep_abandoned_connected_chrome() -> None:
    sweep()


def fixture_pdf() -> bytes:
    """The one-page paper the fixture server serves at /paper.pdf."""
    return PdfBuilder().page().text(72, 72, "Fixture paper with real selectable text.").build()


@pytest.fixture
def public_chrome_trace() -> Iterator[ChromeTrace]:
    trace = ChromeTrace(os.environ["HEARTH_TEST_TRACE"], "public-fixture")
    try:
        yield trace
    finally:
        trace.ended()


@pytest.fixture(autouse=True)
def isolated_engine_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    # Local synthetic servers explicitly opt in to private networking through real policy.
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS", "true")
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__DEFAULT_MIN_INTERVAL_S", "0")
    monkeypatch.setenv("HEARTH_POLICY_DEFAULTS__DEFAULT_JITTER_S", "0")


@pytest.fixture(autouse=True)
def nothing_on_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every Chrome of the tests, a daemon's too, is one that cannot appear on this screen."""
    app = screenless_chrome()
    if app is None:
        return
    monkeypatch.setenv("HEARTH_BROWSER__CHROME_APP", str(app))
    for module in (driver, recovery_browser):
        found = module.discover_chrome

        def discover(chosen: Path | None, bundled: Path | None, found: Any = found) -> Path | None:
            return found(chosen or app, bundled)

        monkeypatch.setattr(module, "discover_chrome", discover)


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

# A page that states its publication three ways (JSON-LD is the most trusted) and no time
# of change, so the server's Last-Modified is reported apart (docs/DESIGN.md 5, Dates).
DATED = """<!doctype html><html lang="en"><head><title>Dated article</title>
<script type="application/ld+json">{"@context": "https://schema.org", "@graph": [
{"@type": "WebPage", "name": "Dated article"},
{"@type": "BlogPosting", "datePublished": "2019-04-16T22:01:01Z"}]}</script>
<meta property="article:published_time" content="2026-03-27T23:45:25.281Z"></head><body>
<main><h1>Dated article</h1><p>Published long ago, as its own markup says three ways.
<time itemprop="datePublished" datetime="2020-01-01">January 2020</time></p></main>
</body></html>"""
DATED_LAST_MODIFIED = "Mon, 26 Oct 2026 15:01:55 GMT"

SHIELD = """<!doctype html><html><head><title>Security check \u00b7 Fixture Shield</title>
</head><body><main><h1 id="title">Security check</h1><p id="sub">Checking your connection</p>
<p>This process is automatic and takes a few seconds.</p></main><script>
setTimeout(() => {{
  document.querySelector('#title').textContent = 'Verified';
  document.querySelector('#sub').textContent = 'All done.';
  {clears}
}}, 600);</script></body></html>"""

# A proof-of-work check page in the shape of the open-source products (script ids and paths,
# a title that says it is checking, "Loading..."). Its script clears it after {delay} ms, as the
# product's does once the work is done; the real product also navigates to the guarded page.
POW = """<!doctype html><html><head><title>Making sure you're not a bot!</title>
<script id="anubis_challenge" type="application/json">{{}}</script>{head}</head><body>
<h1 id="title">Making sure you're not a bot!</h1><p id="status">Loading...</p>
<details open><summary>Why am I seeing this?</summary><p>The site runs a proof-of-work check
against automated traffic. Your browser solves a small calculation and is then let in.</p>
</details>{body}</body></html>"""
POW_CLEARS = "<script>setTimeout(() => location.replace('/article'), {delay});</script>"
POW_CIRCLE = (
    '<h2>Click the Circle</h2><canvas id="click-canvas" width="200" height="200"></canvas>'
    '<form id="circle-form" action="/pass"><input type="hidden" name="id" value="1"></form>'
)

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
<p>The story becomes visible during scrolling, then hides again further down and stays hidden.
It must remain readable because the browser actually observed it.</p></section>
<section style="opacity:0"><p>A permanently invisible paragraph should never appear in the
document even when the browser scrolls through the surrounding article.</p></section></main>
<script>let gone = false; addEventListener('scroll', () => {gone = gone || scrollY >= 2000;
document.querySelector('#story').style.opacity = scrollY > 500 && !gone ? '1' : '0'})</script>""",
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
    "/dated": DATED,
    "/renavigate": "<title>Redirecting</title><script>"
    'setTimeout(() => location.assign("/article"), 200)</script>',
    # The article is in the markup, but its script never yields: Chrome cannot finish it.
    "/busy": """<!doctype html><html lang="en"><head><title>Busy article</title></head><body>
<main><h1>Busy article</h1><p>The replica drains its queue before the operator promotes it.
Each step is written into the change log, and the standby waits until the lag reaches zero.
Only then does the operator switch the traffic, check the error rate and close the ticket.</p>
<p>The script below keeps the page busy forever, so the browser never finishes reading it,
while the text above was in the response all along.</p></main>
<script>for (;;) {}</script></body></html>""",
    # A site's own check that passes by itself (JDM Shield's shape, 2026-11-30): the title
    # stays, the text says it is verified, and a moment later the page it guards loads.
    "/shield-check": SHIELD.format(clears="setTimeout(() => location.assign('/article'), 700);"),
    "/shield-stuck": SHIELD.format(clears=""),
    "/pow-check": POW.format(head="", body=POW_CLEARS.format(delay=4500)),
    "/pow-stuck": POW.format(head="", body=""),
    "/pow-refresh": POW.format(
        head='<meta http-equiv="refresh" content="4;url=/article">', body=""
    ),
    "/pow-circle": POW.format(head="", body=POW_CIRCLE),
    # Nothing but a script that draws nothing.
    "/blank": "<!doctype html><html><head><title></title></head><body>"
    "<script>window.ready = true;</script></body></html>",
    # A wiki script's collapsible table: the toggle goes in the first header cell, every other
    # row is hidden, and a navigation box of the same kind stays closed.
    "/collapsed-table": """<!doctype html><title>Harbour</title><main><h1>Harbour</h1>
<p>The harbour opened in spring and has grown ever since, according to the town record.</p>
<table id="growth"><tbody><tr><th colspan="2">History of expansion</th></tr>
<tr><th>Year</th><th>Berths</th></tr><tr><td>1990</td><td>12</td></tr>
<tr><td>2005</td><td>15</td></tr></tbody></table>
<p>The quay opened later and has been busy ever since, according to the same town record.</p>
<div role="navigation" id="box"><table><tbody><tr><th>Harbour towns</th></tr>
<tr><td>Westquay</td></tr></tbody></table></div></main><script>
for (const id of ['growth', 'box']) {
  const table = document.querySelector('#' + id + ' table, table#' + id);
  const rows = table.querySelectorAll('tr');
  const toggle = document.createElement('span');
  toggle.setAttribute('role', 'button'); toggle.setAttribute('aria-expanded', 'false');
  toggle.innerHTML = '<a href="#">show</a>';
  rows[0].firstElementChild.prepend(toggle);
  rows.forEach((row, i) => { if (i) row.style.display = 'none'; });
}</script>""",
    "/thin": "<!doctype html><title>Opening hours</title><main><p>Closed today.</p></main>",
}


GATE_CHECK = """<!doctype html><title>Just a moment...</title><main><p>Checking your browser.</p>
<button id="pass" onclick="document.cookie='fixture_clearance=ok; path=/; max-age=1800';
location.reload()">I am a person</button></main>"""
BUTTON_CHECK = """<!doctype html><title>Fixture store</title>
<main><h2>Press the button below to proceed.</h2><form action="/visitor/challenge">
<button id="pass" type="submit">Continue</button></form></main>
<script>document.querySelector('form').onsubmit = event => {
  event.preventDefault();
  document.cookie = 'fixture_clearance=ok; path=/; max-age=1800';
  location.reload();
}</script>"""
GATE_CONTENT = """<!doctype html><title>Gated article</title><main><h1>Gated article {path}</h1>
<p>The content behind the check is a plain article. It has enough words to read as real
content rather than a thin page: a person passed the check once in hearth's own window, and
the site remembered that with a cookie which hearth now carries into its throwaway contexts.
</p></main>"""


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
        if path == "/slow-image":
            self._slow_image()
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
        if path in {"/never-ends", "/never-ends-blank", "/no-response"}:
            self._never_ends(path)
            return
        if path == "/vendor-check":
            # A DataDome-shaped 403: the vendor's host in the markup, and an image that keeps
            # the document loading as the vendor's frame does. Nothing leaves the machine.
            self.send_response(403)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<title>shop.example</title><p>Please enable JS and disable any ad blocker</p>"
                b'<div data-host="geo.captcha-delivery.com"></div>'
                b'<img src="/slow-image?delay=6000" alt="">'
            )
            return
        if path.startswith("/gate/"):
            self._gate(path)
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
        if path == "/dated":
            self.send_header("Last-Modified", DATED_LAST_MODIFIED)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError):
            self.wfile.write(body)

    def _never_ends(self, path: str) -> None:
        """A document that never finishes: its text (or none) arrives, the rest never does.

        Ends after 8 s at most, or when the reader goes away, so the server can close.
        """
        ends = time.monotonic() + 8
        if path == "/no-response":
            time.sleep(8)
            return
        text = (
            "<!doctype html><html><head><title>Departures board</title></head><body><main>"
            "<h1>Departures</h1>"
            + "<p>The evening ferry leaves the north pier at seven and calls at both islands "
            "before it returns to the harbour after midnight.</p>" * 8
            if path == "/never-ends"
            else "<!doctype html><html><head><title>Departures board</title>"
        )
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode())
            self.wfile.flush()
            while time.monotonic() < ends:
                time.sleep(0.5)
                self.wfile.write(b" ")
                self.wfile.flush()

    def _slow_image(self) -> None:
        """An image answered after `delay` ms, such as a tracking pixel that hangs."""
        query = parse_qs(urlsplit(self.path).query)
        time.sleep(int(query.get("delay", ["1200"])[0]) / 1000)
        body = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"></svg>'
        # Chrome closes the connection of a request it stopped waiting for.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def _gate(self, path: str) -> None:
        """A check like Cloudflare's: a button stands in for the person passing it."""
        passed = "fixture_clearance=ok" in self.headers.get("Cookie", "")
        button = path.startswith("/gate/button")
        check = BUTTON_CHECK if button else GATE_CHECK
        if path.endswith("/auto"):
            # Presses its own button after a moment, as a person would, but not in a browser
            # under automation: like a real check, it lets the ordinary window through and
            # keeps the reader out. No test can press it: that window is not driven.
            check += (
                "<script>setTimeout(() => { if (!navigator.webdriver) "
                "document.querySelector('#pass').click(); }, 400)</script>"
            )
        body = (GATE_CONTENT.format(path=path) if passed else check).encode()
        self.send_response(200 if passed or button else 403)
        if not (passed or button):
            self.send_header("cf-mitigated", "challenge")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError):
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="session")
def fixture_server() -> Iterator[str]:
    with serve_loopback(FixtureHandler) as port:
        yield f"http://127.0.0.1:{port}"
