"""Public callers can bound the daemon's scrape deadline."""

import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI, HTTPException
from mcp.types import CallToolResult
from typer.testing import CliRunner

from hearth import cli
from hearth.daemon.replies import register
from hearth.daemon.scrape_call import Reads
from hearth.mcp import server as mcp_server
from hearth.models import BrowserChoice, Document, ScrapeOptions
from hearth.tools.reply import Reply, ReplyCall
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies

URL = "https://example.com/guide"


def test_cli_forwards_timeout_and_rejects_invalid_deadlines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float | None] = []

    async def send(name: str, call: ReplyCall) -> Reply:
        assert (name, call.arguments["url"]) == ("scrape", URL)
        seen.append(call.arguments["timeout_s"])
        return Reply(text="fixture")

    monkeypatch.setattr("hearth.daemon.one_shot.reply_once", send)
    runner = CliRunner()
    for flags in ([], ["--timeout", "1.25"]):
        result = runner.invoke(cli.app, ["scrape", URL, *flags])
        assert result.exit_code == 0, result.output
    for invalid in ("0", "121"):
        result = runner.invoke(cli.app, ["scrape", URL, "--timeout", invalid])
        assert result.exit_code == 2 and "timeout" in result.output
    assert seen == [ScrapeOptions().timeout_s, 1.25]


async def test_mcp_forwards_timeout_and_rejects_invalid_deadlines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float | None] = []

    async def scrape(request: ScrapeRequest) -> Document:
        seen.append(request.options.timeout_s)
        return page(request.url)

    installed_replies(monkeypatch, scrape=scrape)
    for options in ({}, {"timeout_s": 1.25}):
        result = await mcp_server.server.call_tool("scrape", {"url": URL, **options})
        assert isinstance(result, CallToolResult) and not result.is_error
    for invalid in (0, 121):
        with pytest.raises(Exception, match="timeout_s"):
            await mcp_server.server.call_tool("scrape", {"url": URL, "timeout_s": invalid})
    assert seen == [ScrapeOptions().timeout_s, 1.25]


@pytest.mark.parametrize(
    ("seconds", "browser"), [(None, "public"), (5.0, "public"), (5.0, "connected")]
)
async def test_daemon_deadline_counts_from_receipt_and_replies_while_cleanup_finishes(
    monkeypatch: pytest.MonkeyPatch, seconds: float | None, browser: BrowserChoice
) -> None:
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)
    received = now - (seconds or 120) + 1
    service = Mock(unwinding_reads=set())
    reads = Reads(service, logging.getLogger(__name__))
    entered, finish = asyncio.Event(), asyncio.Event()
    closing = asyncio.Event()

    async def read(body: ScrapeRequest) -> Document:
        entered.set()
        try:
            await finish.wait()
        finally:
            closing.set()
            await finish.wait()
        return page(body.url)

    monkeypatch.setattr(reads, "_scrape", read)
    body = ScrapeRequest(
        cwd=str(Path.cwd()), url=URL, browser=browser, options=ScrapeOptions(timeout_s=seconds)
    )
    request = Mock(
        state=Mock(received=received), receive=AsyncMock(side_effect=asyncio.Event().wait)
    )
    call = asyncio.create_task(reads.scrape(body, request))
    try:
        await entered.wait()
        now += 1
        # Let due timers, the caller and its canceled child take their turns.
        for _ in range(8):
            await asyncio.sleep(0)
        assert call.done() and closing.is_set()
        doc = call.result()
        if browser == "connected":
            assert doc.error == "Connected browser: timeout" and doc.tier == "connected_browser"
        else:
            assert doc.block and doc.block.kind == "timeout"
        assert service.unwinding_reads
    finally:
        finish.set()
        await call
        await asyncio.gather(*service.unwinding_reads, return_exceptions=True)


@pytest.mark.parametrize(
    ("disconnect", "browser"), [(False, "public"), (False, "connected"), (True, "public")]
)
async def test_installed_scrape_ends_during_request_validation_or_rendering(
    monkeypatch: pytest.MonkeyPatch, disconnect: bool, browser: BrowserChoice
) -> None:
    # A stalled worker must not delay the timeout reply. Closing the peer during
    # a render likewise cancels the call without waiting for a page or executor.
    received = asyncio.get_running_loop().time()
    now = received
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "time", lambda: now)
    entered, finish, left = asyncio.Event(), asyncio.Event(), asyncio.Event()
    closed = asyncio.Event()
    original = asyncio.to_thread

    async def busy(fn, *args, **kwargs):  # type: ignore[no-untyped-def]
        if (fn is ScrapeRequest and not disconnect) or (fn.__name__ == "<lambda>" and disconnect):
            entered.set()
            try:
                await finish.wait()
            finally:
                closed.set()
        return await original(fn, *args, **kwargs)

    async def receive() -> dict[str, str]:
        await left.wait()
        return {"type": "http.disconnect"}

    monkeypatch.setattr(asyncio, "to_thread", busy)
    service = Mock(unwinding_reads=set())
    reads = Mock(service=service, scrape=AsyncMock(return_value=page(URL)))
    app = FastAPI()
    register(app, reads)
    endpoint = next(route.endpoint for route in app.routes if route.name == "tool_reply")
    body = ReplyCall(
        cwd=str(Path.cwd()),
        arguments={"url": URL, "max_chars": 500, "timeout_s": 4, "browser": browser},
        source="cli" if browser == "connected" else "mcp",
        json_output=browser == "connected",
    )
    request = Mock(state=Mock(received=received), receive=receive)
    call = asyncio.create_task(endpoint("scrape", body, request))
    try:
        await entered.wait()
        if disconnect:
            left.set()
        else:
            now += 4
        for _ in range(20):
            await asyncio.sleep(0)
        assert call.done() and closed.is_set()
        if disconnect:
            with pytest.raises(HTTPException) as exc:
                call.result()
            assert exc.value.status_code == 499
        else:
            result = call.result()
            assert result.failed
            if browser == "connected":
                doc = Document.model_validate_json(result.text)
                assert doc.error == "Connected browser: timeout" and doc.tier == "connected_browser"
            else:
                assert "Status: ERROR (timeout)" in result.text
    finally:
        finish.set()
        await asyncio.gather(call, return_exceptions=True)
