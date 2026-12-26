"""Real CLI/MCP → daemon → native host → extension → signed-in JS page → Markdown."""

import asyncio
import contextlib
import json
import os
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import ClassVar
from urllib.parse import urlsplit

import pytest
from mcp.types import CallToolResult
from tests.support import connected_settle, connected_update
from tests.support.connected_chrome_observer import ChromeTrace
from tests.support.connected_trace import TRACE_ENV, record
from tests.support.platform import need_fixture_chrome, needs_connected_browser
from tests.support.shop_page import FORM, PROMPT

from hearth.config import Settings
from hearth.config.connected_browser import catalog
from hearth.config.daemon_paths import paths
from hearth.connected_browser import install as staging
from hearth.connected_browser.install import install
from hearth.connected_browser.protocol import Authorize, Capture, Hello
from hearth.connected_browser.reader import TRACE_KEY
from hearth.connected_browser.service import ConnectedBrowser
from hearth.daemon.client import ServiceClient
from hearth.daemon.lifecycle import ensure_running, stop_daemon
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.snapshot.page import STYLES
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.tools.requests import ScrapeRequest

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]

ARTICLE = b"""<!doctype html><title>Signed-in engineering note</title>
<nav>Unrelated navigation</nav><main><h1>Engineering note</h1><div id="article">Loading</div>
<meta name="csrf-token" content="CSRF_MUST_NOT_LEAK">
<form action="/post" method="POST"><label>Static issue description remains readable.</label>
<input value="FORM_VALUE_MUST_NOT_LEAK"><textarea>PRIVATE_DRAFT_MUST_NOT_LEAK</textarea>
<select><option selected>SELECT_MUST_NOT_LEAK</option></select></form>
<div contenteditable="true">DRAFT_MUST_NOT_LEAK</div>
</main><script>
requestAnimationFrame(() => new IntersectionObserver(async (entries, observer) => {
  if (!entries.some(entry => entry.isIntersecting)) return;
  observer.disconnect();
  const response = await fetch('/data');
  document.querySelector('#article').innerHTML = await response.text();
}).observe(document.querySelector('#article')));
document.querySelector('form').submit(); window.open('/popup');
</script><footer>Unrelated footer</footer>"""
DATA = b"""<h2>Session-protected result</h2><p>The signed-in browser rendered the engineering
note after requestAnimationFrame, IntersectionObserver and an authenticated fetch completed.
This synthetic article gives the end-to-end test a precise passage to verify instead of
mistaking a login page, loading shell or navigation menu for useful content.</p>
<pre><code class="language-python">answer = 42\nassert answer == 42</code></pre>
<table><tr><th>Component</th><th>State</th></tr>
<tr><td>Native bridge</td><td>Working</td></tr></table>
<p>Session-only sentence: the local bridge carries article text while cookies stay in Chrome.</p>"""


class Handler(BaseHTTPRequestHandler):
    hits: ClassVar[list[str]] = []
    protected_sessions: ClassVar[list[bool]] = []

    holding: ClassVar[Event] = Event()
    release: ClassVar[Event] = Event()

    def do_POST(self) -> None:
        if self.path == "/pulse":
            self.send_response(204)
            self.end_headers()
            return
        self.hits.append("POST:" + self.path)
        self.send_error(405)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        self.hits.append(path)
        if path == "/seed":
            self.send_response(200)
            self.send_header(
                "Set-Cookie", "hearth_fixture=synthetic; HttpOnly; SameSite=Lax; Path=/"
            )
            self.send_header(
                "Set-Cookie",
                "strict_fixture=opaque_fixture_session; HttpOnly; SameSite=Strict; Path=/",
            )
            body = b"<title>Synthetic fixture session</title>Ready"
        elif path == "/expire":
            self.send_response(200)
            self.send_header("Set-Cookie", "hearth_fixture=; Max-Age=0; Path=/")
            body = b"<title>Signed out</title>Done"
        elif path == "/s":
            self.hits.append("search " + self.path)
            self.send_response(200)
            body = b"""<title>Search results</title><main><h1>Lamps</h1>
                <div data-component-type="s-search-result"><a href="/dp/B000000003?tracking=x">
                <h2>Desk lamp</h2></a><span class="a-price">
                <span class="a-offscreen" style="opacity:0">$12.50</span>
                <span>$</span><span>12</span><span>50</span></span>
                <span data-cy="delivery-block">Tomorrow</span>
                <aside class="similar-items">
                <span data-cy="delivery-block">Other date</span></aside>
                <input value="private fixture"></div></main>"""
        elif path == "/dp/B0D1XD1ZV3":
            self.hits.append("product " + self.path)
            self.send_response(200)
            body = (
                b'<title>Lamp</title><script type="application/ld+json">'
                b'{"@type":"Product","name":"Lamp","offers":{"@type":"Offer",'
                b'"price":"14.50","priceCurrency":"CAD"},"unused":"PRIVATE_JSON_FIELD"}'
                b"</script><main><h1>Lamp</h1>" + DATA + b"</main>"
            )
        elif path == "/elsewhere":
            self.send_response(302)
            port = self.server.server_port
            self.send_header("Location", f"http://localhost:{port}/frames?from=private")
            body = b""
        elif path == "/dp/B000000001":
            self.send_response(302)
            self.send_header("Location", "/orders")
            body = b""
        elif path == "/dp/B000000002":
            self.send_response(200)
            body = (
                b"<script>history.replaceState({}, '', '#/orders')</script><main>"
                + DATA
                + b"</main>"
            )
        elif path in {"/protected", "/login-with-limit", "/data"}:
            signed_in = "hearth_fixture=synthetic" in self.headers.get("Cookie", "")
            if path != "/data":
                self.protected_sessions.append(signed_in)
            if path == "/data":
                signed_in = (
                    signed_in
                    and "strict_fixture=opaque_fixture_session" in self.headers.get("Cookie", "")
                )
            self.send_response(200 if signed_in else 401)
            if path == "/login-with-limit":
                self.send_header("Retry-After", "0")
            body = (
                (ARTICLE if path == "/protected" else DATA)
                if signed_in
                else (
                    b"<title>Sign in</title><main><h1>Sign in to continue</h1>"
                    b"<p>You must log in to read this page.</p></main>"
                )
            )
        elif path in {"/subscription", "/preview", "/refused"}:
            signed_in = "hearth_fixture=synthetic" in self.headers.get("Cookie", "")
            self.hits.append(f"{path} {'profile' if signed_in else 'public'}")
            self.send_response(403 if path == "/refused" else 200)
            body = (
                b"<title>Fixture note</title><main>" + DATA + b"</main>"
                if path == "/subscription" and signed_in
                else b"<title>Fixture note</title><main><h1>Fixture report</h1><p>First paragraph "
                b"of the fixture report.</p><p>Subscribe to continue reading.</p></main>"
            )
        elif path == "/js-check":
            # Reddit's visitor check: an empty page whose script submits a hidden GET form.
            solved = "solution=solved" in urlsplit(self.path).query
            self.hits.append("/js-check solved" if solved else "/js-check")
            self.send_response(200)
            body = (
                b"<title>Fixture check result</title><main>" + DATA + b"</main>"
                if solved
                else b'<title>Fixture</title><form hidden method="GET" action="/js-check">'
                b'<input type="hidden" name="solution"></form><script>'
                b'document.addEventListener("DOMContentLoaded", () => {'
                b'const form = document.forms[0]; form.elements.namedItem("solution").value ='
                b' "solved"; form.requestSubmit();});</script>'
            )
        elif path == "/post-form":
            self.send_response(200)
            body = (
                b"<title>Fixture form</title><main>" + DATA + b'</main><form method="POST" '
                b'action="/post-form"></form><script>document.addEventListener('
                b'"DOMContentLoaded", () => document.forms[0].requestSubmit());</script>'
            )
        elif path == "/visitor-prompt":
            self.send_response(200)
            body = ("<title>Fixture shop</title><main>" + PROMPT + FORM + "</main>").encode()
        elif path == "/header-check":
            self.send_response(200)
            self.send_header("cf-mitigated", "challenge")
            body = b"<title>Fixture shop</title><main>Please wait.</main>"
        elif path == "/email-login":
            self.send_response(200)
            body = (
                b"<title>Fixture notes</title><main>" + DATA + b"</main>"
                if "hearth_fixture=synthetic" in self.headers.get("Cookie", "")
                else b'<title>Sign In</title><form method="post" action="/email-login">'
                b'<input type="email"><button>Request Code</button></form>'
            )
        elif path == "/shadow-login":
            self.send_response(200)
            body = (
                b'<title>Sign In</title><form method="post"><div id="host"></div>'
                b"<button>Request Code</button></form><script>"
                b"document.querySelector('#host').attachShadow({mode:'open'}).innerHTML="
                b"'<input type=email>';</script>"
            )
        elif path in {"/frames", "/hung"}:
            self.send_response(200)
            extra = (
                b'<iframe src="http://localhost:'
                + str(self.server.server_port).encode()
                + b'/child"></iframe><iframe srcdoc="FRAME_MUST_NOT_LEAK"></iframe>'
                if path == "/frames"
                else b'<img src="/hang">'
            )
            body = b"<title>Fixture article</title><main>" + DATA + b"</main>" + extra
        elif path == "/style-policy":
            self.send_response(200)
            body = (
                f'<link rel="stylesheet" href="http://localhost:{self.server.server_port}/alias.css">'
                '<link rel="stylesheet" href="/ordinary.css">'
                "<title>Paint samples</title><main><p>Two stylesheets for the chart.</p></main>"
            ).encode()
        elif path in {"/alias.css", "/ordinary.css"}:
            self.send_response(200)
            self.send_header("Content-Type", "text/css")
            self.end_headers()
            self.wfile.write(b"p { color: navy }")
            return
        elif path == "/specs":
            time.sleep(1.5)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(connected_settle.LATE.encode())
            return
        elif path in connected_settle.ASSETS:
            delay, kind, payload = connected_settle.ASSETS[path]
            time.sleep(delay)
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(payload)
            return
        elif path == "/settle":
            self.send_response(200)
            body = connected_settle.page(urlsplit(self.path).query)
        elif path in {"/restart-hold", "/update-hold"}:
            self.holding.set()
            self.release.wait(40 if path == "/update-hold" else 15)
            self.send_response(200)
            body = DATA
        elif path == "/hang":
            time.sleep(9)
            self.send_response(200)
            body = b""
        elif path == "/items/redirect":
            self.send_response(302)
            self.send_header("Location", "/orders")
            body = b""
        elif path in {"/limited-redirect", "/zero-wait-redirect"}:
            # A redirect asks for a wait only with a positive Retry-After; Reddit sends 0.
            self.send_response(302)
            self.send_header("Location", "/rate-follow")
            self.send_header("Retry-After", "60" if path == "/limited-redirect" else "0")
            body = b""
        elif path == "/redirect":
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/forbidden")
            body = b""
        elif path == "/slow":
            time.sleep(2)
            self.send_response(200)
            body = b"<title>Slow page</title><main>Late content</main>"
        else:
            self.send_response(200)
            body = b"<title>Fixture</title><main>Fixture page</main>"
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def signed_in_site() -> Iterator[str]:
    Handler.holding.clear()
    Handler.release.clear()
    Handler.hits = []
    Handler.protected_sessions = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class Driver:
    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process

    async def line(self) -> dict[str, object]:
        assert self.process.stdout
        line = await asyncio.wait_for(self.process.stdout.readline(), 30)
        assert line, "Browser fixture driver exited; inspect its stderr"
        return json.loads(line)

    async def command(self, cmd: str, **values: object) -> object:
        assert self.process.stdin
        self.process.stdin.write((json.dumps({"cmd": cmd, **values}) + "\n").encode())
        await self.process.stdin.drain()
        result = await self.line()
        assert result.get("ok"), result
        return result.get("value")


@contextlib.asynccontextmanager
async def browser_driver(
    extension: Path, profile: Path, origin: str, *, extension_id: str = ""
) -> AsyncIterator[Driver]:
    process = await asyncio.create_subprocess_exec(
        "node",
        "tests/support/connected_browser.mjs",
        str(extension),
        str(profile),
        origin,
        sys.executable,
        *([extension_id] if extension_id else []),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    driver = Driver(process)
    try:
        assert (await driver.line()).get("ready")
        yield driver
    except Exception as exc:
        if path := os.environ.get(TRACE_ENV):
            record(
                Path(path),
                "driver-context-exception",
                error=type(exc).__name__,
                load_average=os.getloadavg(),
            )
        raise
    finally:
        try:
            if process.returncode is None:
                try:
                    await asyncio.wait_for(driver.command("close"), 5)
                    assert process.stdin
                    process.stdin.close()
                    await asyncio.wait_for(process.wait(), 5)
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
        finally:
            # Reuse the production exact-profile/PID verification; never broad pkill.
            cleanup = ChromeManager()
            cleanup._profile = profile
            assert await cleanup._terminate_owned(), "Fixture Chrome cleanup failed"


async def wait_connected(connected: bool = True) -> None:
    async with ServiceClient() as client:
        for _ in range(100):
            state = await client.request("GET", "/v1/browser/status")
            if isinstance(state, dict) and state.get("connected") is connected:
                return
            await asyncio.sleep(0.05)
    raise AssertionError(f"Expected native connection state {connected}")


async def cli_read(url: str, *, connected: bool) -> Document:
    command = [str(Path(sys.executable).with_name("hearth")), "scrape", url, "--json"]
    if connected:
        command += ["--browser", "connected"]
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await asyncio.wait_for(process.communicate(), 45)
    assert process.returncode in {0, 1}, stderr.decode()
    assert stdout, stderr.decode()
    return Document.model_validate_json(stdout)


async def test_real_signed_in_read_through_cli_and_mcp(
    signed_in_site: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hcb-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        monkeypatch.setenv("HEARTH_HOME", str(root / "hearth"))
        profile = root / f"chrome-{root.name}"
        profile.mkdir(mode=0o700)
        (root / "hearth").mkdir(mode=0o700)
        (root / "hearth" / "config.toml").write_text(
            "[connected_browser]\nallow_mcp = true\n"
            f'login_fallback_origins = ["{signed_in_site}"]\n'
            '[[connected_read_limits]]\norigin = "http://127.0.0.2:18081"\n'
            '[[connected_read_limits]]\norigin = "http://localhost:18082"\n',
            encoding="utf-8",
        )
        extension = install(paths(), profile)
        await ensure_running()
        try:
            async with browser_driver(extension, profile, signed_in_site) as driver:
                await driver.command("seed", url=signed_in_site + "/seed")
                before = await cli_read(signed_in_site + "/protected", connected=False)
                assert not before.ok and "Session-only sentence" not in before.markdown
                public_hits = Handler.hits.count("/protected")
                await driver.command("connect")
                await wait_connected()
                await driver.command("setupLine", text="Which sites may your agent read?")
                await driver.command("lostPopup")
                await driver.command("lostBatchPopup")
                await driver.command("setupLine", text="Ready on 1 site")
                tabs = await driver.command("tabs")
                after = await cli_read(signed_in_site + "/protected", connected=True)
                assert after.ok, after.model_dump()
                assert after.tier == "connected_browser" and not after.cached
                assert "Session-only sentence" in after.markdown
                assert "| Native bridge | Working |" in after.markdown
                assert "```python\nanswer = 42\nassert answer == 42\n```" in after.markdown
                assert "MUST_NOT_LEAK" not in after.model_dump_json()
                assert "Static issue description" in after.markdown
                assert any(
                    w.startswith("connected_browser_fields_omitted:")
                    for w in after.diagnostics.warnings
                )
                assert "POST:/post" not in Handler.hits and "/popup" not in Handler.hits
                assert "opaque_fixture_session" not in after.model_dump_json()
                assert await driver.command("tabs") == tabs
                result = await mcp_server.server.call_tool(
                    "scrape",
                    {
                        "url": signed_in_site + "/protected",
                        "browser": "connected",
                    },
                )
                assert isinstance(result, CallToolResult) and not result.is_error
                assert any(
                    "Session-only sentence" in item.text
                    for item in result.content
                    if item.type == "text"
                )
                assert (
                    Handler.hits.count("/protected") == public_hits + 2
                )  # Both uncached connected reads reached Chrome.
                Handler.protected_sessions.clear()
                auto = await cli_read(signed_in_site + "/protected", connected=False)
                assert auto.ok and auto.tier == "connected_browser", auto.model_dump()
                assert "connected_login_fallback" in auto.diagnostics.warnings
                assert "Session-only sentence" in auto.markdown and not auto.cached
                answer = await mcp_server.server.call_tool(
                    "scrape", {"url": signed_in_site + "/protected"}
                )
                assert isinstance(answer, CallToolResult) and not answer.is_error
                assert any(
                    "Session-only sentence" in item.text
                    for item in answer.content
                    if item.type == "text"
                )
                assert Handler.protected_sessions == [False, True, False, True]
                wall = await cli_read(signed_in_site + "/visitor-prompt", connected=True)
                assert wall.block and wall.block.kind == "waf_generic", wall.model_dump()
                assert wall.status == "blocked" and not wall.markdown
                assert "/visitor/challenge" not in Handler.hits
                header_wall = await cli_read(signed_in_site + "/header-check", connected=True)
                assert header_wall.block and header_wall.block.kind == "cloudflare_challenge"
                assert header_wall.status == "blocked" and not header_wall.markdown
                email_url = signed_in_site + "/email-login"
                email_read = await cli_read(email_url, connected=False)
                assert (
                    email_read.tier == "connected_browser"
                    and "Session-only sentence" in email_read.markdown
                )
                email_reply = await mcp_server.server.call_tool("scrape", {"url": email_url})
                assert isinstance(email_reply, CallToolResult) and not email_reply.is_error
                assert any(
                    "Session-only sentence" in item.text
                    for item in email_reply.content
                    if item.type == "text"
                )
                assert "POST:/email-login" not in Handler.hits
                shadow = await cli_read(signed_in_site + "/shadow-login", connected=False)
                assert shadow.status == "login_wall" and "login_evidence" not in shadow.meta
                assert Handler.hits.count("/shadow-login") == 1
                limited = await cli_read(signed_in_site + "/login-with-limit", connected=False)
                assert not limited.ok and Handler.protected_sessions[-2:] == [True, False]
                assert await driver.command("tabs") == tabs
                async with ServiceClient() as client:
                    frames = await client.scrape(
                        ScrapeRequest(
                            cwd=str(root), url=signed_in_site + "/frames", browser="connected"
                        )
                    )
                    assert frames.ok, frames.error
                    assert "Session-only sentence" in frames.markdown
                    assert "FRAME_MUST_NOT_LEAK" not in frames.model_dump_json()
                    assert "/child" not in Handler.hits
                    assert "connected_browser_frames_omitted" in frames.diagnostics.warnings
                    started = time.monotonic()
                    hung = await client.scrape(
                        ScrapeRequest(
                            cwd=str(root),
                            url=signed_in_site + "/hung",
                            browser="connected",
                            options=ScrapeOptions(timeout_s=20),
                        )
                    )
                    assert time.monotonic() - started < 3
                    assert hung.ok, hung.model_dump()
                    assert "connected_browser_incomplete" not in hung.diagnostics.warnings
                    await _settling(client, signed_in_site)
                await driver.command("seed", url=signed_in_site + "/expire")
                expired = await cli_read(signed_in_site + "/protected", connected=True)
                assert not expired.ok and "Session-only sentence" not in expired.markdown
                Handler.protected_sessions.clear()
                expired_auto = await cli_read(signed_in_site + "/protected", connected=False)
                assert expired_auto.status == "login_wall" and expired_auto.tier == "browser"
                assert Handler.protected_sessions == [False, False]
                await _limited_reads(driver, signed_in_site, root / "hearth" / "config.toml")
                await _product_links(signed_in_site, root / "hearth" / "config.toml")
                await _restart_during_read(driver, signed_in_site, tabs)
                await _failure_paths(driver, signed_in_site, tabs)
                for file in (root / "hearth").rglob("*"):
                    if file.is_file():
                        contents = file.read_bytes()
                        assert b"opaque_fixture_session" not in contents, file
                        assert b"Session-only sentence" not in contents, file
                started = time.monotonic()
                await stop_daemon()
                assert time.monotonic() - started < 4
                await driver.command("setupLine", text="Waiting for hearth")
                await driver.command("disconnect")  # Cancel a pending resume while Hearth is down.
                await ensure_running()
                await wait_connected(False)
                await driver.command("connect")
                await wait_connected()
                await driver.command("allowSuggested")
                assert (await driver.command("restart", interruptedGrant=True))["tabs"] == tabs
                state = await driver.command("state")
                assert state["connected"] is False and state["origins"] == [signed_in_site]
                await wait_connected(False)
                await driver.command("connect")
                await wait_connected()
                state = await driver.command("restartBrowser")
                assert state["connected"] is False and state["origins"] == [signed_in_site]
                assert state["connectOnStartup"] is False
                await driver.command("startupPreference", enabled=True)
                await driver.command("restart")  # A worker wake must not start a session.
                await wait_connected(False)
                state = await driver.command("restartBrowser", expectConnected=True)
                assert state["connected"] and state["origins"] == [signed_in_site]
                await wait_connected()
        finally:
            await connected_update.stop_fixture_daemon()


async def _settling(client: ServiceClient, origin: str) -> None:
    for activity in ("late", "data", "hang,beacon,carousel,late,grow"):
        url = f"{origin}/settle?activity={activity}"
        started = time.monotonic()
        doc = await client.scrape(ScrapeRequest(cwd=str(Path.cwd()), url=url, browser="connected"))
        assert doc.ok and connected_settle.LATE in doc.markdown
        assert connected_settle.DESCRIPTION in doc.markdown
        if "grow" in activity:
            assert all(f"Detail number {i}." in doc.markdown for i in range(1, 11))
        assert "connected_browser_incomplete" not in doc.diagnostics.warnings
        assert time.monotonic() - started < 6  # Both the old 8 s cap and early capture fail.

    page = f"{origin}/settle?activity="
    # The data answers 1.7 s after the old 2 s release, and a timer draws it 0.6 s later.
    late = await cli_read(page + "chain", connected=True)
    assert late.ok and connected_settle.RESULT in late.markdown
    assert "connected_browser_incomplete" not in late.diagnostics.warnings
    # The JSON names the data requests and why the wait ended; the text reply does not.
    trace = json.loads(late.meta[TRACE_KEY])
    assert trace["ended_by"] == "settled" and trace["settled"] and not trace["incomplete"]
    results = next(r for r in trace["requests"] if r["path"] == "/results")
    assert results["status"] == 200 and results["method"] == "GET" and results["data"]
    assert results["start_ms"] > 1400 and results["end_ms"] - results["start_ms"] >= 2000
    assert "QUERY_MUST_NOT_LEAK" not in late.model_dump_json()
    assert TRACE_KEY not in render_document(late)
    # A data request that never answers releases the read once it is three seconds old.
    started = time.monotonic()
    poll = await client.scrape(
        ScrapeRequest(cwd=str(Path.cwd()), url=page + "poll", browser="connected")
    )
    assert poll.ok and "connected_browser_incomplete" in poll.diagnostics.warnings
    assert time.monotonic() - started < 4.5

    partial = await client.scrape(
        ScrapeRequest(
            cwd=str(Path.cwd()),
            url=f"{origin}/settle?activity=grow",
            browser="connected",
            options=ScrapeOptions(timeout_s=3),
        )
    )
    assert partial.ok and "connected_browser_incomplete" in partial.diagnostics.warnings


async def _restart_during_read(driver: Driver, origin: str, tabs: object) -> None:
    # Restart with the startup checkbox OFF while an owned tab is waiting for headers.
    assert not (await driver.command("state"))["connectOnStartup"]
    async with ServiceClient() as client:
        read = asyncio.create_task(
            client.scrape(
                ScrapeRequest(
                    cwd=str(Path.cwd()),
                    url=origin + "/restart-hold",
                    browser="connected",
                )
            )
        )
        try:
            assert await asyncio.to_thread(Handler.holding.wait, 5)
            before = await client.request("GET", "/v1/browser/status")
            await stop_daemon()
            result = await read
            assert not result.ok and "disconnected" in (result.error or "")
        finally:
            Handler.release.set()
    await ensure_running()
    await wait_connected()
    async with ServiceClient() as client:
        after = await client.request("GET", "/v1/browser/status")
    assert before["idle_expires_at"] == after["idle_expires_at"]
    assert await driver.command("tabs") == tabs
    assert Handler.hits.count("/restart-hold") == 1


async def _product_links(origin: str, config: Path) -> None:
    original = await asyncio.to_thread(config.read_text)
    await asyncio.to_thread(
        config.write_text,
        original + f'\n[[connected_product_pages]]\norigin = "{origin}"\nlayout = "amazon"\n',
    )
    try:
        url = origin + "/dp/B0D1XD1ZV3"
        result = await cli_read(origin + "/Lamp/dp/B0D1XD1ZV3/ref=sr_1?th=1", connected=True)
        assert result.ok and result.url == result.final_url == url, result.model_dump()
        assert result.markdown.startswith("**Product** Lamp\n- **Price** CAD 14.50")
        assert "PRIVATE_JSON_FIELD" not in result.model_dump_json()
        assert [hit for hit in Handler.hits if hit.startswith("product ")] == [
            "product /dp/B0D1XD1ZV3"
        ]
        redirect = await cli_read(origin + "/dp/B000000001", connected=True)
        assert redirect.status == "blocked" and "/orders" not in Handler.hits
        spa = await cli_read(origin + "/dp/B000000002", connected=True)
        assert spa.status == "blocked" and not spa.markdown
    finally:
        await asyncio.to_thread(config.write_text, original)


async def _limited_reads(driver: Driver, origin: str, config: Path) -> None:
    original = await asyncio.to_thread(config.read_text)
    limits = (
        f'\n[[connected_read_limits]]\norigin = "{origin}"\n'
        'path_prefixes = ["/items", "/protected"]\nautomatic_reads_per_hour = 1\n'
    )
    await asyncio.to_thread(config.write_text, original + limits)
    try:
        await driver.command("seed", url=origin + "/seed")
        direct = await cli_read(origin + "/orders", connected=True)
        redirect = await cli_read(origin + "/items/redirect", connected=True)
        assert direct.status == redirect.status == "blocked"
        assert "/items/redirect" in Handler.hits and "/orders" not in Handler.hits
        Handler.protected_sessions.clear()
        allowed = await cli_read(origin + "/protected", connected=False)
        assert allowed.tier == "connected_browser" and "Session-only sentence" in allowed.markdown
        limited = await cli_read(origin + "/protected", connected=False)
        assert limited.status == "login_wall" and "hourly" in " ".join(limited.diagnostics.warnings)
        assert Handler.protected_sessions == [False, True, False]
    finally:
        await asyncio.to_thread(config.write_text, original)


async def _failure_paths(driver: Driver, origin: str, tabs: object) -> None:
    async with ServiceClient() as client:
        redirect = await client.scrape(
            ScrapeRequest(
                cwd=str(Path.cwd()),
                url=origin + "/redirect",
                browser="connected",
            )
        )
        assert not redirect.ok and "/forbidden" not in Handler.hits
        limited = await client.scrape(
            ScrapeRequest(
                cwd=str(Path.cwd()), url=origin + "/limited-redirect", browser="connected"
            )
        )
        assert (
            limited.status == "blocked" and limited.block and limited.block.kind == "rate_limited"
        )
        assert "/rate-follow" not in Handler.hits
        followed = await client.scrape(
            ScrapeRequest(
                cwd=str(Path.cwd()), url=origin + "/zero-wait-redirect", browser="connected"
            )
        )
        assert followed.ok and "/rate-follow" in Handler.hits, followed.error
        slow = await client.scrape(
            ScrapeRequest(
                cwd=str(Path.cwd()),
                url=origin + "/slow",
                browser="connected",
                options=ScrapeOptions(timeout_s=0.2),
            )
        )
        assert not slow.ok and "timeout" in (slow.error or "")
        assert await driver.command("tabs") == tabs
        await driver.command("revoke")
        before = Handler.hits.count("/protected")
        denied = await client.scrape(
            ScrapeRequest(
                cwd=str(Path.cwd()),
                url=origin + "/protected",
                browser="connected",
            )
        )
        assert not denied.ok and Handler.hits.count("/protected") == before
        assert await driver.command("tabs") == tabs


async def test_staged_update_and_configured_startup(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hcu-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        monkeypatch.setenv("HEARTH_HOME", str(root / "home"))
        profile = root / f"chrome-{root.name}"
        profile.mkdir(mode=0o700)
        extension = install(paths(), profile)
        await ensure_running()
        try:
            async with browser_driver(extension, profile, signed_in_site) as driver:
                await connected_update.exercise(
                    driver, extension, signed_in_site, Handler, wait_connected
                )
        finally:
            await connected_update.stop_fixture_daemon()


async def test_full_restart_replaces_legacy_registration_before_the_first_read(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hcm-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        monkeypatch.setenv("HEARTH_HOME", str(root / "home"))
        profile = root / f"chrome-{root.name}"
        profile.mkdir(mode=0o700)
        with monkeypatch.context() as patch:
            patch.setattr(staging, "EXTENSION_ASSETS", connected_update.legacy_package(root))
            extension = install(paths(), profile)
        await ensure_running()
        try:
            async with browser_driver(extension, profile, signed_in_site) as driver:
                await driver.command("connect")
                await wait_connected()
                await driver.command("grant")
                legacy = await driver.command("registration")
                assert legacy["active"].endswith("/worker.js") and legacy["version"] == "1.0.0"
                (paths().home / "config.toml").write_text(
                    "[connected_startup]\nenabled = true\n", encoding="utf-8"
                )
                install(paths())
                assert not (extension / "worker.js").exists()
                build = (extension.parent / "build").read_text(encoding="utf-8")
                await driver.command("restartBrowser", withoutPopup=True)
                async with ServiceClient() as client, asyncio.timeout(10):
                    while True:
                        state = await client.request("GET", "/v1/browser/status")
                        if (
                            state["connected"]
                            and state["worker_build"] == state["manifest_build"] == build
                        ):
                            break
                        await asyncio.sleep(0.05)
                assert state["origins"] == [signed_in_site]
                document = await cli_read(signed_in_site + "/frames", connected=True)
                assert document.ok and "Session-only sentence" in document.markdown
                current = await driver.command("registration")
                assert current["active"].endswith("/background.js") and not current.get("waiting")
        finally:
            await connected_update.stop_fixture_daemon()


async def test_catalog_search_navigation_and_chrome_capture(
    signed_in_site: str, monkeypatch: pytest.MonkeyPatch, public_chrome_trace: ChromeTrace
) -> None:
    # Exercise the reviewed grammar on loopback with the actual Chrome snapshot representation.
    monkeypatch.setattr(catalog, "_origins", lambda: {signed_in_site: "amazon"})
    bridge = ConnectedBrowser(PolicyGate(Settings(connected_shops=[{"origin": signed_in_site}])))
    session = bridge.connect(Hello(version=1, connected=True, origins=(signed_in_site,)))
    manager = ChromeManager()
    url = signed_in_site + "/s?k=desk+lamp&page=2"
    try:
        async with manager.page() as page, asyncio.timeout(15):
            await public_chrome_trace.observe(page.context.browser)
            pending = asyncio.create_task(
                bridge.scrape(signed_in_site + "/s?page=2&k=desk%20lamp", ScrapeOptions())
            )
            command = await bridge.next_command(session)
            assert command["url"] == url
            for destination, allowed in ((signed_in_site + "/orders", False), (url, True)):
                await bridge.event(
                    session,
                    Authorize(id=command["id"], request="nav", method="GET", url=destination),
                )
                assert (await bridge.next_command(session))["allow_filtered"] is allowed
            await page.goto(url)
            cdp = await page.context.new_cdp_session(page)
            snapshot = await cdp.send(
                "DOMSnapshot.captureSnapshot", {"computedStyles": list(STYLES)}
            )
            await bridge.event(
                session,
                Capture(
                    id=command["id"],
                    url=url,
                    final_url=page.url,
                    snapshot=snapshot,
                    http_status=200,
                ),
            )
            doc = await pending
            assert (
                doc.markdown == f"- [Desk lamp]({signed_in_site}/dp/B000000003) · $12.50 · Tomorrow"
            )
            assert "private fixture" not in doc.model_dump_json()
            assert "search /s?k=desk+lamp&page=2" in Handler.hits
    finally:
        await bridge.close()
        await manager.close()
