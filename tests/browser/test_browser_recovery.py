"""Production recovery through the shared engine and its captured artifact."""

import asyncio
import json
import os
import tempfile
from pathlib import Path

import pytest
from mcp.types import CallToolResult
from tests.support.probe_site import serve

from hearth.config import Settings
from hearth.daemon.lifecycle import stop_daemon
from hearth.egress.bridge import ProxyBridge
from hearth.egress.errors import EgressUnavailable
from hearth.engine.browser_recovery import reader
from hearth.engine.router import Engine
from hearth.mcp import server as mcp_server
from hearth.models import ScrapeOptions
from hearth.output.document import render_header

pytestmark = pytest.mark.browser

ARTICLE = (
    "<main><h1>Recovery fixture</h1><p>The recovered chapter contains the requested "
    "engineering example.</p><pre><code>result = 42</code></pre>"
    + "<p>Engineers inspect the request path, measure the response, verify the result, "
    "and preserve the source document. This local example exercises the complete "
    "reader with deterministic content and no external dependencies.</p>" * 5 + "</main>"
)
CHALLENGE = (
    "<title>Just a moment...</title><p>Checking your browser</p><script>"
    "if (!navigator.webdriver) { document.title = 'Recovery fixture'; "
    "document.body.innerHTML = " + repr(ARTICLE) + "; }</script>"
)


async def test_normal_engine_automatically_recovers_and_returns_its_snapshot():
    with serve() as origin:
        origin.html["/article"] = CHALLENGE
        url = origin.url("/article", host="127.0.0.1")
        async with Engine(Settings(browser_recovery={"enabled": True})) as engine:
            before = await engine.scrape(url, ScrapeOptions(fresh=True, browser_recovery=False))
            assert before.status == "blocked"
            after = await engine.scrape_with_artifact(url, ScrapeOptions(fresh=True))
            assert after.document.ok, after.document.model_dump()
            assert after.document.tier == "browser_recovery"
            assert "requested engineering example" in after.document.markdown
            assert "result = 42" in after.document.markdown
            assert after.snapshot is not None
            assert after.snapshot.final_url == url
            cached = await engine.scrape(url)
            assert cached.cached and cached.tier == "browser_recovery"
            assert "requested engineering example" in cached.markdown


async def test_page_numbers_after_check_retain_the_original_snapshot():
    numbers = "<main>" + "".join(f"<p>{i}</p>" for i in range(90)) + "</main>"
    with serve() as origin:
        origin.html["/index"] = CHALLENGE.replace(repr(ARTICLE), repr(numbers))
        url = origin.url("/index", host="127.0.0.1")
        async with Engine(Settings(browser_recovery={"enabled": True})) as engine:
            read = await engine.scrape_with_artifact(url, ScrapeOptions(fresh=True))
            assert read.document.status == "blocked" and not read.document.markdown
            assert "browser_recovery_failed" in read.document.diagnostics.warnings
            assert read.snapshot and read.snapshot.title == "Just a moment..."


async def test_recovery_admission_failure_preserves_public_403(monkeypatch: pytest.MonkeyPatch):
    admissions = []

    class RefusingRecoveryRelay(ProxyBridge):
        async def validate(self, url: str) -> None:
            admissions.append(url)
            raise EgressUnavailable("direct")

    monkeypatch.setattr(reader, "ProxyBridge", RefusingRecoveryRelay)
    with serve() as origin:
        origin.html["/wall"] = "<title>Just a moment...</title><p>Checking your browser</p>"
        origin.statuses["/wall"] = 403
        url = origin.url("/wall", host="127.0.0.1")
        settings = Settings(settle={"challenge_max_s": 0.3})
        async with Engine(settings) as engine:
            read = await engine.scrape_with_artifact(url, ScrapeOptions(fresh=True, fallback=False))
        assert admissions and len(origin.timestamps("/wall")) == 1
        document = read.document
        assert document.status == "blocked" and document.http_status == 403
        assert document.block and document.block.kind == "cloudflare_challenge"
        assert document.meta["recovery_failure_phase"] == "navigation_commit"
        assert read.snapshot and read.snapshot.http_status == 403
        header = render_header(document)
        assert "browser_recovery_failed" in header and "Next step:" in header


async def _cli_scrape(url: str, *flags: str) -> tuple[int | None, dict[str, object], str]:
    cli = await asyncio.create_subprocess_exec(
        "uv",
        "run",
        "hearth",
        "scrape",
        url,
        "--fresh",
        "--json",
        *flags,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await cli.communicate()
    return cli.returncode, json.loads(stdout), stderr.decode() + stdout.decode()


async def _mcp_text(arguments: dict[str, object]) -> str:
    reply = await mcp_server.server.call_tool("scrape", arguments)
    assert isinstance(reply, CallToolResult) and not reply.is_error
    return "\n".join(item.text for item in reply.content if item.type == "text")


@pytest.mark.parametrize(
    "config", ["", "[browser_recovery]\nenabled = true\n"], ids=["default", "enabled-true"]
)
async def test_cli_and_mcp_use_automatic_recovery(monkeypatch, config):
    # The real subprocess daemon needs a short, isolated Unix-socket path as well.
    with (
        tempfile.TemporaryDirectory(prefix="hr-", dir=os.environ["TMPDIR"]) as home,
        serve() as origin,
    ):
        monkeypatch.setenv("HEARTH_HOME", home)
        monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
        (Path(home) / "config.toml").write_text(config)
        origin.html["/article"] = CHALLENGE
        url = origin.url("/article", host="127.0.0.1")
        try:
            code, document, output = await _cli_scrape(url)
            assert code == 0, output
            assert document["tier"] == "browser_recovery"
            assert "requested engineering example" in str(document["markdown"])
            text = await _mcp_text({"url": url, "fresh": True})
            assert "requested engineering example" in text
            assert "result = 42" in text
            # Off for one call: the ordinary reader's wall comes back.
            code, document, output = await _cli_scrape(url, "--no-browser-recovery")
            assert code == 1 and document["status"] == "blocked", output
            assert document["tier"] != "browser_recovery"
            text = await _mcp_text({"url": url, "fresh": True, "browser_recovery": False})
            assert "requested engineering example" not in text
        finally:
            await stop_daemon()


async def test_repeated_403_check_releases_browser_before_second_full_wait(monkeypatch):
    monkeypatch.setattr(reader, "REPEATED_CHECK_LIMIT_S", 0.1)
    with serve() as origin:
        origin.html["/stays"] = "<title>Just a moment...</title><p>Checking your browser</p>"
        origin.statuses["/stays"] = 403
        url = origin.url("/stays", host="127.0.0.1")
        settings = Settings(browser_recovery={"enabled": True}, settle={"challenge_max_s": 1})
        async with Engine(settings) as engine:
            result = await engine.scrape(url, ScrapeOptions(fresh=True))
        assert result.status == "blocked" and not result.markdown
        assert result.meta.get("recovery_error_message_untrusted") == "Repeated check still present"
        assert len(origin.timestamps("/stays")) == 2
