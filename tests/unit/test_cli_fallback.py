"""The paid fallback switch on every command that reads pages, and other CLI option names."""

import tempfile
from pathlib import Path

import pytest
from mcp.types import CallToolResult
from typer.testing import CliRunner

from hearth import cli
from hearth.crawl.site_reader import Fetch, SiteReader
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResponse
from hearth.tools.reply import Reply, ReplyCall
from hearth.tools.requests import SearchRequest
from tests.support.fake_engine import FakeEngine, page
from tests.support.platform import ABSOLUTE_CWD
from tests.support.reply_service import installed_replies
from tests.unit.test_evidence_connected import QUESTION, URLS, Spy, block, tool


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

    monkeypatch.setattr("hearth.daemon.one_shot.reply_once", request)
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

    monkeypatch.setattr("hearth.daemon.one_shot.reply_once", request)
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
    monkeypatch.chdir(Path(tempfile.gettempdir()))
    arguments = {"query": "q", "scrape_top": 1, **({} if fallback is None else {"fallback": False})}
    result = await mcp_server.server.call_tool("search", arguments)
    assert isinstance(result, CallToolResult) and not result.is_error
    assert sent[0].scrape_top == 1 and sent[0].fallback is fallback


@pytest.mark.parametrize(
    "command", ["evidence", "map", "crawl", "changes", "outline", "batch-scrape"]
)
def test_public_unpaid_flags_on_read_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str
) -> None:
    calls: list[ReplyCall] = []

    async def request(name: str, call: ReplyCall) -> Reply:
        calls.append(call)
        return Reply(text="fixture")

    monkeypatch.setattr("hearth.daemon.one_shot.reply_once", request)
    extra = ["-o", str(tmp_path / "pages")] if command == "crawl" else []
    result = CliRunner().invoke(
        cli.app, [command, "example.org", "--no-fallback", "--browser", "public", *extra]
    )
    assert result.exit_code == 0, result.output
    assert calls[0].source == "cli"
    assert calls[0].public_only
    assert calls[0].no_fallback or calls[0].arguments.get("fallback") is False


@pytest.mark.parametrize("command", ["evidence", "batch_scrape", "outline"])
async def test_cli_can_exclude_paid_and_connected_reads(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    url = URLS[0]
    called_with: list[ScrapeOptions | None] = []

    class Public(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            called_with.append(options)
            return block(url)

    args: dict[str, object] = {"urls": [url]}
    if command == "evidence":
        args["question"] = QUESTION
    elif command == "outline":
        args = {"url": url}
    else:
        args["fallback"] = False
    spy = Spy()
    async with tool(monkeypatch, Public()) as (http, connected):
        monkeypatch.setattr(connected, "scrape", spy)
        response = await http.post(
            "/v1/reply/tools/" + command,
            json={
                "cwd": ABSOLUTE_CWD,
                "source": "cli",
                "arguments": args,
                "public_only": True,
                "no_fallback": True,
            },
        )
    response.raise_for_status()
    reply = Reply.model_validate(response.json())
    assert "waf_generic" in reply.text
    assert not spy.calls
    assert called_with and all(options and options.fallback is False for options in called_with)


@pytest.mark.parametrize("command", ["map", "crawl"])
async def test_discovery_page_reads_inherit_the_unpaid_cli_choice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: str
) -> None:
    urls = (URLS[0] + "/", URLS[0] + "/child")
    visited: dict[str, bool | None] = {}

    class Pages(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            visited[url] = options.fallback if options else None
            return page(url, links=urls[1:])

    async def missing(*args: object, **kwargs: object) -> Fetch:
        return Fetch(404)

    async def no_sitemap(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(SiteReader, "fetch", missing)
    monkeypatch.setattr(SiteReader, "read_sitemap", no_sitemap)
    args: dict[str, object] = {"url": urls[0], "limit": 2}
    if command == "crawl":
        args["out_dir"] = str(tmp_path / "crawl")
    async with tool(monkeypatch, Pages()) as (http, _):
        response = await http.post(
            "/v1/reply/tools/" + command,
            json={"cwd": str(tmp_path), "source": "cli", "arguments": args, "no_fallback": True},
        )
    response.raise_for_status()
    reply = Reply.model_validate(response.json())
    assert not reply.tool_error, reply.text
    assert visited == dict.fromkeys(urls if command == "crawl" else urls[:1], False)


async def test_outline_next_pdf_window_preserves_read_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = URLS[0]
    doc = page(url)
    doc = doc.model_copy(
        update={
            "content_type": "pdf",
            "diagnostics": doc.diagnostics.model_copy(update={"warnings": ("pdf_partial",)}),
            "meta": {"pdf_pages": "100", "pdf_first_page": "1", "pdf_last_page": "20"},
        }
    )
    async with tool(monkeypatch, FakeEngine({url: doc})) as (http, _):
        response = await http.post(
            "/v1/reply/tools/outline",
            json={
                "cwd": ABSOLUTE_CWD,
                "source": "cli",
                "arguments": {"url": url},
                "public_only": True,
                "no_fallback": True,
            },
        )
    response.raise_for_status()
    text = Reply.model_validate(response.json()).text
    next_call = next(line for line in text.splitlines() if "hearth outline " in line)
    assert "--first-page 21" in next_call
    assert "--browser public" in next_call and "--no-fallback" in next_call
