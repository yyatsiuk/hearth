"""Public callers can bound the daemon's scrape deadline."""

import pytest
from mcp.types import CallToolResult
from typer.testing import CliRunner

from hearth import cli
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions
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
