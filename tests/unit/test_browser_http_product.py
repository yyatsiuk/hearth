"""The optional native tier is reached through the engine, CLI and actual MCP call_tool."""

import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest.importorskip("curl_cffi")

from mcp.types import CallToolResult

from hearth.cache.store import document_key
from hearth.config import Settings, paths
from hearth.daemon.lifecycle import ensure_running
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.impersonate.client import BrowserHTTPClient
from hearth.engine.impersonate.controller import BrowserHTTP
from hearth.engine.result import ScrapeResult
from hearth.engine.router import Engine
from hearth.mcp import server as mcp_server
from hearth.models import ScrapeOptions
from tests.support.browser_http_site import ARTICLE, resource_site
from tests.support.browser_read import install_browser_read
from tests.support.connected_update import stop_fixture_daemon
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_browser_http_native import local_settings


async def test_normal_engine_uses_native_recovery_and_separates_cache():
    async with resource_site() as (root, requests, _, _):
        settings = local_settings(
            browser_http={"enabled": True},
            policy_defaults={
                "allow_private_hosts": True,
                "default_min_interval_s": 0.25,
                "default_jitter_s": 0,
            },
        )
        async with Engine(settings, passes=None) as engine:
            result = await engine.scrape(root + "/file.txt")
            assert result.ok and result.tier == "browser_http", result.model_dump()
            assert result.markdown == ARTICLE
            cached = await engine.scrape(root + "/file.txt")
            assert cached.cached and cached.tier == "browser_http"
            assert len(requests) == 2
            assert requests[0][1]["user-agent"].startswith("hearth/")
            assert "Chrome/152" in requests[1][1]["user-agent"]
            assert requests[1][2] - requests[0][2] >= 0.24
    on, off = ScrapeOptions(browser_http=True), ScrapeOptions(browser_http=False)
    assert document_key(root, on) != document_key(root, off)


async def test_cli_and_mcp_read_native_recovery() -> None:
    (paths().home / "config.toml").write_text(
        "[policy_defaults]\nallow_private_hosts=true\ndefault_min_interval_s=0\n"
        "default_jitter_s=0\n",
        encoding="utf-8",
    )
    async with resource_site() as (root, requests, _, _):
        url = root + "/file.txt"
        # A timed-out CLI could leave its detached daemon too early in startup to stop.
        await ensure_running()
        try:
            cli = await asyncio.create_subprocess_exec(
                str(Path(sys.executable).with_name("hearth")),
                "scrape",
                url,
                "--fresh",
                "--json",
                "--browser-http",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(cli.communicate(), 15)
            finally:
                if cli.returncode is None:
                    cli.kill()
                    await cli.wait()
            assert cli.returncode == 0, stderr.decode() + stdout.decode()
            result = json.loads(stdout)
            assert result["tier"] == "browser_http" and result["markdown"] == ARTICLE
            reply = await mcp_server.server.call_tool(
                "scrape", {"url": url, "fresh": True, "browser_http": True}
            )
            assert isinstance(reply, CallToolResult) and not reply.is_error
            assert ARTICLE.strip() in "\n".join(
                item.text for item in reply.content if item.type == "text"
            )
            assert len(requests) == 4
            assert "Chrome/152" in requests[3][1]["user-agent"]
        finally:
            await stop_fixture_daemon()


def raw(status=403, headers=None):
    return RawResource(
        "https://example-forum.com/file.pdf",
        "https://example-forum.com/file.pdf",
        status,
        {"cf-mitigated": "challenge", **(headers or {})},
        b"Bot wall",
        datetime.now(UTC),
    )


@pytest.mark.parametrize("status,headers", [(401, {}), (429, {}), (403, {"retry-after": "0"})])
async def test_terminal_original_never_attempts_transport(monkeypatch, status, headers):
    async def unexpected(*args, **kwargs):
        pytest.fail("Terminal response cannot be retried")

    monkeypatch.setattr(BrowserHTTPClient, "fetch", unexpected)
    source = raw(status, headers)
    controller = BrowserHTTP(Settings(), SchemeGate())
    assert (
        await controller.recover(
            from_raw(source), source, ScrapeOptions(browser_http=True), time.monotonic() + 10
        )
        is None
    )


@pytest.mark.parametrize(
    "status,headers", [(429, {}), (403, {"retry-after": "0"}), (503, {"retry-after": "30"})]
)
async def test_native_rate_limit_can_never_be_empty_success(monkeypatch, status, headers):
    async def fetch(*args, **kwargs):
        return raw(status, headers)

    monkeypatch.setattr(BrowserHTTPClient, "fetch", fetch)
    source = raw()
    result = await BrowserHTTP(Settings(), SchemeGate()).recover(
        from_raw(source), source, ScrapeOptions(browser_http=True), time.monotonic() + 10
    )
    assert (
        result
        and result.document.status == "blocked"
        and result.document.block.kind == "rate_limited"
    )
    assert not result.document.markdown


async def test_a_native_success_is_the_file_whatever_its_retry_after(monkeypatch):
    async def fetch(*args, **kwargs):
        return RawResource(
            "https://example-forum.com/file.txt",
            "https://example-forum.com/file.txt",
            200,
            {"content-type": "text/plain", "retry-after": "30"},
            b"Readable file text",
            datetime.now(UTC),
        )

    monkeypatch.setattr(BrowserHTTPClient, "fetch", fetch)
    source = raw()
    result = await BrowserHTTP(Settings(), SchemeGate()).recover(
        from_raw(source), source, ScrapeOptions(browser_http=True), time.monotonic() + 10
    )
    assert result and result.document.ok and result.document.markdown == "Readable file text"
    assert result.document.tier == "browser_http" and "retry_after" not in result.document.meta


async def test_native_401_keeps_existing_browser_with_passes_path(monkeypatch):
    source = raw()

    async def direct(*args, **kwargs):
        return source

    async def native(*args, **kwargs):
        return raw(401)

    async def browser(url, options, deadline, *, use_passes):
        assert use_passes
        doc = from_raw(source).model_copy(
            update={"status": "ok", "block": None, "markdown": ARTICLE, "tier": "browser"}
        )
        return ScrapeResult(doc)

    monkeypatch.setattr(BrowserHTTPClient, "fetch", native)
    async with Engine(Settings(), gate=SchemeGate(), passes=None) as engine:
        monkeypatch.setattr(engine.direct, "fetch", direct)
        install_browser_read(monkeypatch, engine, browser)
        result = await engine.public.tiers(
            source.url, ScrapeOptions(browser_http=True), time.monotonic() + 10, True
        )
    assert result.document.ok and result.document.tier == "browser"
    assert "browser_http_no_content" in result.document.diagnostics.warnings
