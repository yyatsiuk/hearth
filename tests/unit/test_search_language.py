"""`lang`: the same option on the command line and in MCP, and what the engines are asked."""

from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult
from pydantic import ValidationError
from typer.testing import CliRunner

from hearth import cli
from hearth.config import SearchSettings
from hearth.daemon.tool_registry import catalog
from hearth.mcp import server as mcp_server
from hearth.models import SearchOptions, SearchResponse
from hearth.search.client import SearxngClient
from hearth.search.parsing import engine_language
from hearth.tools.reply import Reply, ReplyCall
from hearth.tools.requests import SearchRequest
from tests.support.reply_service import installed_replies


@pytest.mark.parametrize("command", ["search", "batch-search", "evidence"])
@pytest.mark.parametrize(("flags", "expected"), [([], None), (["--lang", "uk"], "uk")])
def test_every_search_command_takes_lang(
    monkeypatch: pytest.MonkeyPatch, command: str, flags: list[str], expected: str | None
) -> None:
    sent: list[ReplyCall] = []

    async def request(name: str, call: ReplyCall) -> Reply:
        sent.append(call)
        return Reply(text="fixture")

    monkeypatch.setattr("hearth.daemon.one_shot.reply_once", request)
    result = CliRunner().invoke(cli.app, [command, "плівка", *flags])
    assert result.exit_code == 0, result.output
    assert sent[0].arguments["lang"] == expected


async def test_mcp_search_takes_a_language_code_and_refuses_anything_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[SearchOptions] = []

    async def search(request: SearchRequest) -> SearchResponse:
        sent.append(request.options)
        return SearchResponse(query=request.query)

    installed_replies(monkeypatch, search=search)
    monkeypatch.chdir(Path("/tmp"))
    result = await mcp_server.server.call_tool("search", {"query": "q", "lang": "UK"})
    assert isinstance(result, CallToolResult) and not result.is_error
    assert sent[0].lang == "uk"
    with pytest.raises(ToolError, match="lang"):
        await mcp_server.server.call_tool("search", {"query": "q", "lang": "Ukrainian"})
    assert len(sent) == 1


def test_the_listed_lang_argument_is_a_plain_string() -> None:
    # A `pattern` in the listing cost about 60 input tokens a turn for each tool that has
    # `lang` and told the agent nothing; the code is checked when the call arrives.
    listed = {tool["name"]: tool for tool in catalog("all").tools}
    for name in ("search", "batch_search", "evidence"):
        assert listed[name]["inputSchema"]["properties"]["lang"] == {"type": "string"}


def test_a_language_is_a_code_searxng_accepts() -> None:
    assert [SearchOptions(lang=v).lang for v in ("de-DE", " PT-BR", "all", "auto", "")] == [
        "de-DE",
        "pt-BR",
        "all",
        "auto",
        None,
    ]
    with pytest.raises(ValidationError):
        SearchOptions(lang="de_DE")


def test_engines_are_asked_for_every_language_unless_the_query_is_ascii() -> None:
    assert engine_language("PostgreSQL 18 asynchronous I/O", SearchOptions()) is None
    assert engine_language("антигравійна плівка", SearchOptions()) == "all"
    assert engine_language("crème brûlée", SearchOptions()) == "all"
    assert engine_language("антигравійна плівка", SearchOptions(lang="uk")) == "uk"
    assert engine_language("python", SearchOptions(lang="en")) == "en"


async def test_the_language_goes_to_every_engine_request() -> None:
    seen: list[httpx.Request] = []

    def backend(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"results": []})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        await client.search("плівка", SearchOptions(engines="a,b"))
        await client.search("film", SearchOptions(engines="a,b"))
        await client.search("film", SearchOptions(engines="a,b", lang="de"))
    finally:
        await client.close()
    assert [r.url.params.get("language") for r in seen] == ["all", "all", None, None, "de", "de"]
