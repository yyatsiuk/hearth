"""`lang`: the same option on the command line and in MCP, and what the engines are asked."""

import tempfile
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
from hearth.daemon.tool_support import ToolCall
from hearth.mcp import server as mcp_server
from hearth.models import SearchOptions, SearchResponse
from hearth.search.client import SearxngClient
from hearth.search.health import retry_fact
from hearth.search.output import render_search
from hearth.search.parsing import engine_language, letter_language
from hearth.tools.caller import replying
from hearth.tools.reply import Reply, ReplyCall
from hearth.tools.requests import EvidenceAnswer, EvidenceRequest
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

    async def evidence(_: ToolCall, request: EvidenceRequest) -> EvidenceAnswer:
        sent.append(request.options)
        empty = SearchResponse(query=request.query)
        return EvidenceAnswer(search=empty, pages=(), search_ms=0, elapsed_ms=0)

    installed_replies(monkeypatch)
    monkeypatch.setattr(ToolCall, "evidence", evidence)
    monkeypatch.chdir(Path(tempfile.gettempdir()))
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


@pytest.mark.parametrize(
    ("text", "inferred"),
    [
        ('"ПАНЕЛІ" USB', "all"),
        ("джерело енергії", "uk"),
        ("Ґрунт", "uk"),
        ("български език", "all"),
        ("къща щастие", "all"),
        ("Мінск горад", "all"),
        ("Беларусь і Мінск", "all"),  # noqa: RUF001 - Belarusian conjunction
        ("ліси", "uk"),
        ("ўкраїнський", "all"),
        ("コーヒー 豆", "ja"),
        ("サーバー 設定", "ja"),
        ("ラーメン 東京", "ja"),
        ("ー", "all"),
        ("ٹماٹر ڈبہ", "all"),
        ("پھلوں کے درخت", "all"),
        ("بڑا", "all"),
        ("єдність", "uk"),
        ("съёмные окна", "ru"),
        ("электрика", "all"),
        ("ёлка", "all"),
        ("ауа райы", "all"),  # noqa: RUF001 - Kazakh
        ("хэл шинжлэл", "all"),
        ("мэдээ", "all"),
        ("Киргизия кыргыз тили", "all"),
        ("ёлочные игрушки", "ru"),
        ("қызыл экран", "all"),
        ("тіл экраны", "all"),
        ("өңү экраны", "all"),
        ("اردو زبان", "all"),
        ("سلام", "all"),
        ("مسائل", "all"),
        ("طاقة الرياح", "ar"),
        ("νερό", "el"),
        ("מים", "he"),
        ("빗물 정원", "ko"),
        ("水を集める", "ja"),
        ("حديقة الأمطار", "ar"),
        ("панель", "all"),
        ("теплі тёплые", "all"),
        ("ўрокі", "all"),
        ("солнечные πάνελ", "all"),
        ("水力發電", "all"),
        ("Wärmepumpe", "all"),
        ("قیمت پنل", "all"),
    ],
)
async def test_only_duckduckgo_gets_an_identifiable_language(text: str, inferred: str) -> None:
    sent = {}

    def record(req: httpx.Request) -> httpx.Response:
        sent[req.url.params["engines"]] = req.url.params["language"]
        return httpx.Response(200, json={"results": []})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(record))
    try:
        for lang in (None, "de"):
            await client.search(text, SearchOptions(engines="duckduckgo web,yahoo", lang=lang))
            assert sent == {"duckduckgo web": lang or inferred, "yahoo": lang or "all"}
    finally:
        await client.close()


async def test_ascii_engine_requests_keep_their_exact_bytes() -> None:
    paths = []

    def record(req: httpx.Request) -> httpx.Response:
        paths.append(req.url.raw_path)
        return httpx.Response(200, json={"results": []})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(record))
    try:
        await client.search('"solar power" cost', SearchOptions(engines="duckduckgo web,yahoo"))
    finally:
        await client.close()
    assert sorted(paths) == [
        b"/search?format=json&q=%22solar+power%22+cost&pageno=1&engines=yahoo",
        b"/search?format=json&q=solar+power+cost&pageno=1&engines=duckduckgo+web",
    ]


async def test_empty_general_engine_suggests_language_only_for_an_implicit_non_ascii_search() -> (
    None
):
    def empty(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(empty))
    try:
        for query, lang, hint in (
            ('"ліси"', None, True),
            ("film", None, False),
            ("Zürich weather", None, False),
            ("Мінск горад", None, False),
            ("плівка", "uk", False),
        ):
            response = await client.search(
                query, SearchOptions(engines="duckduckgo web,custom", lang=lang)
            )
            ddg, custom = response.engines
            assert ddg.ok is (not hint)
            assert ("try lang" in (ddg.reason or "")) is hint
            assert custom.ok and custom.reason == "no results"
            if hint:
                assert "plain words" in (ddg.reason or "")
                assert retry_fact(ddg) == "duckduckgo web returned no results"
                with replying("cli", "search"):
                    assert "try --lang" in render_search(response)
    finally:
        await client.close()


def test_each_distinctive_urdu_letter_rules_out_arabic() -> None:
    for letter in "ٹڈڑںےھ":
        assert letter_language("طاقة " + letter) is None
