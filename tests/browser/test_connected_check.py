"""A visitor check in the public reader, read again through the connected browser.

Real CLI/MCP → daemon → hidden public Chrome (empty profile) meets a one-button check →
native host → extension → the fixture profile, which holds the site's cookie, reads the
page. Every request reaches only the local fixture server, which logs whether it carried
the cookie: cookie-less requests come from the public reader, cookie requests from the
connected profile.
"""

import asyncio
import contextlib
import os
import tempfile
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar
from urllib.parse import urlsplit

import pytest
from mcp.types import CallToolResult
from tests.browser.test_connected_any_site import MODE, wait_broad
from tests.browser.test_connected_any_site import profile as profile  # noqa: PLC0414
from tests.browser.test_connected_read import Driver, browser_driver, cli_read, wait_connected
from tests.support.connected_update import stop_fixture_daemon
from tests.support.platform import need_fixture_chrome, needs_connected_browser
from tests.support.shop_page import FORM, PROMPT

from hearth.config.daemon_paths import paths
from hearth.connected_browser.after_check import PREFERRED, READ, UNAVAILABLE
from hearth.connected_browser.install import install
from hearth.connected_browser.quota import CEILING
from hearth.daemon.lifecycle import ensure_running
from hearth.engine.ladder.signed_in import MET_CHECK
from hearth.mcp import server as mcp_server

pytestmark = [pytest.mark.browser, pytest.mark.connected, needs_connected_browser]

COOKIE = "hearth_fixture=synthetic"
PRODUCT = (
    "<title>Brass desk lamp</title><main><h1>Brass desk lamp</h1>"
    "<p>A synthetic product page: the brass desk lamp has a weighted base, a fabric cord "
    "and a dimmer. This sentence is served only to a browser holding the site's cookie.</p>"
    "<p>Price: 120 units. In stock.</p></main>"
)
CHECK = "<title>Fixture shop</title><main>" + PROMPT + FORM + "</main>"


class Shop(BaseHTTPRequestHandler):
    # (path, carried the cookie) for every request, in arrival order.
    log: ClassVar[list[tuple[str, bool]]] = []
    settle_hits: ClassVar[list[float]] = []

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        cookie = COOKIE in self.headers.get("Cookie", "")
        self.log.append((path, cookie))
        headers = {"Content-Type": "text/html"}
        status = 200
        if path == "/seed":
            headers["Set-Cookie"] = COOKIE + "; HttpOnly; SameSite=Lax; Path=/"
            body = "<title>Fixture session</title>Ready"
        elif path in {"/products/lamp", "/products/shade", "/orders/1"}:
            # The site shows its check to a browser without its cookie, as shops do.
            body = PRODUCT if cookie else CHECK
        elif path == "/products/always-check":
            body = CHECK
        elif path == "/products/owner":
            headers["Cache-Control"] = "no-store"
            if cookie:
                body = PRODUCT
            else:
                status = 403
                headers["cf-mitigated"] = "challenge"
                body = "<title>Just a moment...</title><main>Checking your browser</main>"
        elif path == "/products/settles":
            if cookie:
                self.settle_hits.append(time.monotonic())
            if "fixture_reloaded=1" in self.headers.get("Cookie", ""):
                body = PRODUCT
            else:
                status = 403
                headers.update({"cf-mitigated": "challenge", "Cache-Control": "no-store"})
                body = "<title>Just a moment...</title><main>Checking your browser</main>"
                if cookie:  # Only the connected fixture profile is offered this page's reload.
                    body += """<script>setTimeout(() => {
                      document.cookie = 'fixture_reloaded=1; SameSite=Lax; Path=/';
                      location.reload();
                    }, 3000);</script>"""
        else:
            body = "<title>Fixture</title><main>Fixture page</main>"
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body.encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def shop() -> Iterator[str]:
    Shop.log = []
    Shop.settle_hits = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def requests(path: str) -> list[bool]:
    """Whether each request for `path` carried the cookie."""
    return [cookie for seen, cookie in Shop.log if seen == path]


@pytest.mark.parametrize("action", ["complete", "mcp", "still_blocked", "skip", "revoke", "expire"])
async def test_owner_closing_the_separate_tab_retries_only_the_requested_page(
    shop: str, profile: Path, action: str
) -> None:
    if action == "mcp":
        (paths().home / "config.toml").write_text(
            "[connected_browser]\nallow_mcp = true\n", encoding="utf-8"
        )
    extension = install(paths(), profile)
    path = "/products/owner"
    completed = action in {"complete", "mcp"}
    retried = completed or action == "still_blocked"
    try:
        await ensure_running()
        async with browser_driver(extension, profile, shop) as driver:
            await driver.command("grant")
            await driver.command("connect")
            await wait_connected()
            await driver.command("enableOwnerCheck")
            tabs = await driver.command("tabs")
            async with asyncio.TaskGroup() as tasks:
                if action == "mcp":
                    pending = tasks.create_task(
                        mcp_server.server.call_tool(
                            "scrape",
                            {"url": shop + path, "browser": "connected", "timeout_s": 120},
                        )
                    )
                else:
                    pending = tasks.create_task(cli_read(shop + path, connected=True))
                async with asyncio.timeout(20):
                    while True:
                        if (await driver.command("state")).get("check"):
                            break
                        await asyncio.sleep(0.2)
                assert requests(path) == [False]
                tab = await driver.command("openOwnerCheck", url=shop + path)
                assert requests(path) == [False, False]
                # A separate fixture endpoint stands in for the site granting access.
                # Its tab closing must not resume the reader.
                if completed:
                    await driver.command("seed", url=shop + "/seed")
                assert not pending.done() and requests(path) == [False, False]
                if not retried:
                    if action != "expire":
                        await driver.command(action)
                    assert not (await pending).ok
                    assert any(t["id"] == tab for t in await driver.command("tabs"))
                await driver.command("closeOwnerCheck", tab=tab)
            doc = pending.result()
            assert requests(path) == [False, False] + ([completed] if retried else [])
            if action == "mcp":
                assert isinstance(doc, CallToolResult) and not doc.is_error
                assert any("weighted base" in t.text for t in doc.content if t.type == "text")
            else:
                assert doc.url == shop + path and doc.tier == "connected_browser"
                if completed:
                    assert doc.ok and "weighted base" in doc.markdown
                elif action != "revoke":
                    assert doc.status == "blocked" and doc.block
                    assert doc.block.kind == "cloudflare_challenge"
            assert await driver.command("tabs") == tabs
            assert (await driver.command("state"))["check"] is None
    finally:
        await stop_fixture_daemon()


async def test_visitor_check_is_read_through_the_connected_browser(
    shop: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hcc-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        monkeypatch.setenv("HEARTH_HOME", str(root / "hearth"))
        profile = root / f"chrome-{root.name}"
        profile.mkdir(mode=0o700)
        (root / "hearth").mkdir(mode=0o700)
        # Four automatic attempts an hour: (a) CLI and MCP, the retry after connecting, and
        # (b); (d) meets the ceiling.
        (root / "hearth" / "config.toml").write_text(
            "[connected_browser]\nallow_mcp = true\n\n"
            f'[connected_check_fallback]\norigins = ["{shop}"]\n\n'
            f'[[connected_read_limits]]\norigin = "{shop}"\n'
            'path_prefixes = ["/products"]\nautomatic_reads_per_hour = 4\n',
            encoding="utf-8",
        )
        extension = install(paths(), profile)
        await ensure_running()
        try:
            async with browser_driver(extension, profile, shop) as driver:
                await driver.command("seed", url=shop + "/seed")
                await driver.command("grant")
                # Opening the window connected it, so the person pauses it here.
                await driver.command("disconnect")
                await driver.command("setupLine", text="Paused")
                await _not_connected(shop)
                await driver.command("connect")
                await wait_connected()
                tabs = await driver.command("tabs")
                await _reads_after_a_check(shop)
                await _retry_after_connecting(shop)
                await _connected_tab_meets_the_check(shop)
                # Clear the remembered origin without spending another automatic attempt.
                assert (await cli_read(shop + "/products/lamp", connected=True)).ok
                await _outside_the_path_limit(shop)
                await _hourly_ceiling(shop)
                assert await driver.command("tabs") == tabs  # every read closed its tab
                for file in (root / "hearth").rglob("*"):
                    if file.is_file():
                        assert b"weighted base" not in file.read_bytes(), file
        finally:
            await stop_fixture_daemon()


async def test_any_site_mode_reads_after_a_check_on_an_origin_in_no_list(
    shop: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any-site mode is the consent: no origin list, no grant, no path rule, one read."""
    need_fixture_chrome()
    with tempfile.TemporaryDirectory(prefix="hcc-", dir=os.environ["TMPDIR"]) as directory:
        root = await asyncio.to_thread(Path(directory).resolve)
        monkeypatch.setenv("HEARTH_HOME", str(root / "hearth"))
        profile = root / f"chrome-{root.name}"
        profile.mkdir(mode=0o700)
        (root / "hearth").mkdir(mode=0o700)
        (root / "hearth" / "config.toml").write_text(
            "[connected_any_site]\nenabled = true\nper_origin_per_hour = 3\n"
            'allow_protected = ["127.0.0.1"]\n',
            encoding="utf-8",
        )
        extension = install(paths(), profile)
        await ensure_running()
        try:
            async with browser_driver(extension, profile, shop) as driver:
                await driver.command("seed", url=shop + "/seed")
                await wait_broad((extension.parent / "build").read_text(encoding="utf-8"))
                tabs = await driver.command("tabs")
                url = shop + "/products/lamp"
                result = await cli_read(url, connected=False)
                assert result.ok and result.tier == "connected_browser", result.model_dump()
                assert READ in result.diagnostics.warnings and "weighted base" in result.markdown
                seen = requests("/products/lamp")
                assert seen.count(True) == 1 and seen[-1] is True and not any(seen[:-1]), seen
                await _check_reloads_in_one_inactive_tab(driver, shop)
                # The profile is shown the check too: the public result stands, nothing pressed.
                met = await cli_read(shop + "/products/always-check", connected=False)
                assert met.status == "blocked", met.model_dump()
                assert MET_CHECK in met.diagnostics.warnings, met.model_dump()
                assert "/visitor/challenge" not in {path for path, _ in Shop.log}
                # The per-origin hourly ceiling of the mode applies to these reads.
                limited = await cli_read(shop + "/products/shade", connected=False)
                assert limited.status == "blocked" and CEILING in limited.diagnostics.warnings
                assert not any(requests("/products/shade"))
                assert await driver.command("tabs") == tabs
        finally:
            await stop_fixture_daemon()


async def test_retry_after_verification_then_mcp_uses_chrome_first(
    profile: Path, shop: str
) -> None:
    (paths().home / "config.toml").write_text(MODE, encoding="utf-8")
    extension = install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(extension, profile, shop) as driver:
            await wait_broad((extension.parent / "build").read_text(encoding="utf-8"))
            tabs = await driver.command("tabs")
            path = "/products/owner"
            first = await cli_read(shop + path, connected=False)
            assert first.status == "blocked" and MET_CHECK in first.diagnostics.warnings
            assert not any(requests(path))
            await driver.command("seed", url=shop + "/seed")
            retry = await cli_read(shop + path, connected=False)
            assert retry.ok and not retry.cached and "weighted base" in retry.markdown
            assert requests(path).count(True) == 1
            reply = await mcp_server.server.call_tool("scrape", {"url": shop + "/products/lamp"})
            assert isinstance(reply, CallToolResult) and not reply.is_error
            text = " ".join(item.text for item in reply.content if item.type == "text")
            assert PREFERRED in text and "weighted base" in text
            assert requests("/products/lamp") == [True]
            assert await driver.command("tabs") == tabs
    finally:
        await stop_fixture_daemon()


async def test_named_evidence_reads_a_visitor_check_in_the_fixture_profile(
    profile: Path, shop: str
) -> None:
    (paths().home / "config.toml").write_text(
        '[connected_any_site]\nenabled = true\nallow_protected = ["127.0.0.1"]\n', encoding="utf-8"
    )
    extension = install(paths(), profile)
    try:
        await ensure_running()
        async with browser_driver(extension, profile, shop) as driver:
            await driver.command("seed", url=shop + "/seed")
            await wait_broad((extension.parent / "build").read_text(encoding="utf-8"))
            tabs = await driver.command("tabs")
            path = "/products/lamp"
            reply = await mcp_server.server.call_tool(
                "evidence",
                {"question": "What is the base of the desk lamp?", "urls": [shop + path]},
            )
            assert isinstance(reply, CallToolResult) and not reply.is_error
            text = "\n".join(item.text for item in reply.content if item.type == "text")
            assert "weighted base" in text and "connected_browser" in text, text
            seen = requests(path)
            assert len(seen) >= 2 and seen[-1] is True and not any(seen[:-1]), seen
            assert "/visitor/challenge" not in {path for path, _ in Shop.log}
            assert await driver.command("tabs") == tabs
    finally:
        await stop_fixture_daemon()


async def _check_reloads_in_one_inactive_tab(driver: Driver, shop: str) -> None:
    await driver.command("watchTabs")
    start = time.monotonic()
    settled = await cli_read(shop + "/products/settles", connected=False)
    seen = requests("/products/settles")
    events = await driver.command("tabEvents")
    print(
        f"Inactive check: {settled.status}, {settled.tier}, {time.monotonic() - start:.2f}s, "
        f"requests with fixture session: {seen}, Chrome tab events: {events}",
        flush=True,
    )
    assert len(events["created"]) == 1
    assert not events["created"][0]["active"] and not events["activated"]
    assert settled.ok and settled.tier == "connected_browser", settled.model_dump()
    assert PREFERRED in settled.diagnostics.warnings and "weighted base" in settled.markdown
    assert seen == [True, True]
    assert settled.http_status == 200 and seen.count(True) == 2
    first, reloaded = Shop.settle_hits
    print(f"Fixture server saw a second request after {reloaded - first:.2f}s.", flush=True)


async def _not_connected(shop: str) -> None:
    """A listed site with no connected profile: the public result, and how to connect."""
    result = await cli_read(shop + "/products/shade", connected=False)
    assert result.status == "blocked" and result.block, result.model_dump()
    assert result.block.kind == "waf_generic" and UNAVAILABLE in result.diagnostics.warnings
    assert "hearth unlock" in result.block.suggestion
    assert "Open Hearth from Chrome's extensions menu" in result.block.suggestion
    assert requests("/products/shade") and not any(requests("/products/shade"))


async def _retry_after_connecting(shop: str) -> None:
    """The retry the line asks for: the remembered block goes to the profile alone."""
    before = len(requests("/products/shade"))
    result = await cli_read(shop + "/products/shade", connected=False)
    assert result.ok and READ in result.diagnostics.warnings, result.model_dump()
    assert requests("/products/shade")[before:] == [True]


async def _reads_after_a_check(shop: str) -> None:
    """(a) The public reader meets the check; the connected profile reads the product."""
    url = shop + "/products/lamp"
    result = await cli_read(url, connected=False)
    assert result.ok and result.tier == "connected_browser", result.model_dump()
    assert READ in result.diagnostics.warnings and not result.cached
    assert "weighted base" in result.markdown
    assert result.diagnostics.egress == "connected_browser"
    seen = requests("/products/lamp")
    # The public reader asked first, without the cookie; then exactly one signed-in read.
    assert seen.count(True) == 1 and seen[-1] is True and not any(seen[:-1]), seen
    # MCP, a minute later: the public block is remembered, so only the profile is asked.
    answer = await mcp_server.server.call_tool("scrape", {"url": url})
    assert isinstance(answer, CallToolResult) and not answer.is_error
    text = "\n".join(item.text for item in answer.content if item.type == "text")
    assert "weighted base" in text and READ in text, text
    assert requests("/products/lamp")[len(seen) :] == [True]


async def _connected_tab_meets_the_check(shop: str) -> None:
    """(b) The profile is shown the check too: the public result, saying so."""
    result = await cli_read(shop + "/products/always-check", connected=False)
    assert result.status == "blocked" and result.block, result.model_dump()
    assert result.block.kind == "waf_generic" and result.tier == "browser"
    assert MET_CHECK in result.diagnostics.warnings and not result.markdown
    assert "met a check on this page too" in result.block.suggestion
    assert requests("/products/always-check").count(True) == 1
    assert "/visitor/challenge" not in {path for path, _ in Shop.log}  # nothing was pressed


async def _outside_the_path_limit(shop: str) -> None:
    """(c) A page of a listed site outside its path limit is never read with the session."""
    result = await cli_read(shop + "/orders/1", connected=False)
    assert result.status == "blocked" and result.block and result.block.kind == "waf_generic"
    assert not {READ, MET_CHECK, CEILING} & set(result.diagnostics.warnings)
    assert requests("/orders/1") and not any(requests("/orders/1")), Shop.log


async def _hourly_ceiling(shop: str) -> None:
    """(d) The hour's attempts are used up: the public block, with the ceiling warning."""
    before = list(Shop.log)
    result = await cli_read(shop + "/products/lamp", connected=False)
    assert result.status == "blocked" and result.block, result.model_dump()
    assert CEILING in result.diagnostics.warnings and "hourly ceiling" in result.block.suggestion
    assert Shop.log == before  # remembered block, and no tab was opened
