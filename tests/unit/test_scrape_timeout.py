"""Public callers can bound the daemon's scrape deadline."""

import pytest
from mcp.types import CallToolResult
from typer.testing import CliRunner

from hearth import cli, mcp_server
from hearth.daemon.schemas import ScrapeRequest
from hearth.models import Document, ScrapeOptions
from tests.support.fake_engine import page

URL = "https://example.com/guide"


def test_cli_forwards_timeout_and_rejects_invalid_deadlines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float | None] = []

    def send(method: str, endpoint: str, request: ScrapeRequest) -> Document:
        assert (method, endpoint, request.url) == ("POST", "/v1/scrape", URL)
        seen.append(request.options.timeout_s)
        return page(request.url)

    monkeypatch.setattr(cli, "request_sync", send)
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

    class Client:
        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def scrape(self, request: ScrapeRequest) -> Document:
            seen.append(request.options.timeout_s)
            return page(request.url)

    monkeypatch.setattr(mcp_server, "ServiceClient", Client)
    for options in ({}, {"timeout_s": 1.25}):
        result = await mcp_server.server.call_tool("scrape", {"url": URL, **options})
        assert isinstance(result, CallToolResult) and not result.is_error
    for invalid in (0, 121):
        with pytest.raises(Exception, match="timeout_s"):
            await mcp_server.server.call_tool("scrape", {"url": URL, "timeout_s": invalid})
    assert seen == [ScrapeOptions().timeout_s, 1.25]
