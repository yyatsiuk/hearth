"""The paid fallback switch on every command that reads pages, and other CLI option names."""

from pathlib import Path

import pytest
from mcp.types import CallToolResult
from typer.testing import CliRunner

from hearth import cli, mcp_server
from hearth.daemon.reply_protocol import Reply, ReplyCall
from hearth.daemon.schemas import SearchRequest
from hearth.models import SearchOptions, SearchResponse
from tests.support.reply_service import installed_replies


@pytest.mark.parametrize(
    ("flags", "expected"), [([], None), (["--no-fallback"], False), (["--fallback"], True)]
)
@pytest.mark.parametrize("command", ["scrape", "batch-scrape", "search", "batch-search"])
def test_paid_fallback_can_be_switched_per_command(
    monkeypatch: pytest.MonkeyPatch, command: str, flags: list[str], expected: bool | None
) -> None:
    sent: list[ReplyCall] = []

    async def request(name: str, call: ReplyCall) -> Reply:
        assert name == command.replace("-", "_")
        sent.append(call)
        return Reply(text="fixture")

    monkeypatch.setattr(cli, "reply_once", request)
    result = CliRunner().invoke(cli.app, [command, "https://example.com/", *flags])
    assert result.exit_code == 0, result.output
    assert sent[0].arguments["fallback"] is expected


@pytest.mark.parametrize("flag", ["--max-chars", "--max-chars-each"])
def test_batch_scrape_takes_the_per_page_budget_under_either_name(
    monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    sent: list[ReplyCall] = []

    async def request(name: str, call: ReplyCall) -> Reply:
        sent.append(call)
        return Reply(text="fixture")

    monkeypatch.setattr(cli, "reply_once", request)
    result = CliRunner().invoke(cli.app, ["batch-scrape", "https://example.com/", flag, "1200"])
    assert result.exit_code == 0, result.output
    assert sent[0].arguments["max_chars_each"] == 1200


@pytest.mark.parametrize("fallback", [None, False])
async def test_mcp_search_passes_the_paid_fallback_choice(
    monkeypatch: pytest.MonkeyPatch, fallback: bool | None
) -> None:
    sent: list[SearchOptions] = []

    async def search(request: SearchRequest) -> SearchResponse:
        sent.append(request.options)
        return SearchResponse(query=request.query)

    installed_replies(monkeypatch, search=search)
    monkeypatch.chdir(Path("/tmp"))
    arguments = {"query": "q", "scrape_top": 1, **({} if fallback is None else {"fallback": False})}
    result = await mcp_server.server.call_tool("search", arguments)
    assert isinstance(result, CallToolResult) and not result.is_error
    assert sent[0].scrape_top == 1 and sent[0].fallback is fallback
