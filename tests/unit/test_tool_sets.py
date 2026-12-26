"""Tool catalogs keep their definitions and give stale prompts an actionable reply."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult
from pydantic import ValidationError

from hearth.config import Settings
from hearth.mcp import server as mcp_server
from hearth.tools.sets import (
    ALL_INSTRUCTIONS,
    CORE_TOOLS,
    RESEARCH_TOOLS,
    SMALL_TOOLS,
    TOOL_SETS,
    ToolSet,
)
from tests.support.reply_service import installed_replies

server = mcp_server.server
UPFRONT_MARK = "anthropic/alwaysLoad"
_LEAN = {"core": CORE_TOOLS, "small": SMALL_TOOLS, "research": RESEARCH_TOOLS}


@pytest.fixture(autouse=True)
def with_installed_tools(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    installed_replies(monkeypatch)
    yield
    server.use_tools("all")


async def _listing() -> list[dict[str, object]]:
    return [tool.model_dump(by_alias=True) for tool in await server.list_tools()]


async def _text(name: str, arguments: dict[str, object]) -> str:
    reply = await server.call_tool(name, arguments)
    assert isinstance(reply, CallToolResult)
    return "\n".join(item.text for item in reply.content if item.type == "text")


async def test_core_is_the_default_and_all_still_lists_every_tool_exactly_as_before() -> None:
    assert Settings().mcp.tools == "core"
    server.use_tools("all")
    before = await _listing()
    assert len(before) == 17
    assert "offers" in {tool["name"] for tool in before}
    assert {"availability", "cars"}.isdisjoint(tool["name"] for tool in before)
    assert server.instructions == ALL_INSTRUCTIONS

    server.use_tools("core")
    server.use_tools("all")

    assert await _listing() == before
    assert server.instructions == ALL_INSTRUCTIONS


@pytest.mark.parametrize("tool_set", ["core", "small", "research"])
async def test_a_lean_set_lists_its_tools_with_their_full_set_definitions(
    tool_set: ToolSet,
) -> None:
    full = {tool["name"]: tool for tool in await _listing()}

    server.use_tools(tool_set)
    lean = await _listing()

    assert {tool["name"] for tool in lean} == set(_LEAN[tool_set])
    assert all(tool == full[tool["name"]] for tool in lean)
    unlisted = set(full) - set(_LEAN[tool_set])
    assert "offers" in unlisted
    named = set(re.findall(r"\b[a-z_]+\b", server.instructions or ""))
    assert not named & unlisted, named & unlisted
    assert len(server.instructions or "") < len(ALL_INSTRUCTIONS)


async def test_only_the_page_reader_asks_to_be_shown_from_the_start() -> None:
    # Lean sets are compared to the complete definitions above, including metadata.
    server.use_tools("all")
    marked = {t.name for t in await server.list_tools() if (t.meta or {}).get(UPFRONT_MARK)}
    assert marked == {"scrape"}


@pytest.mark.parametrize("tool_set", TOOL_SETS)
def test_the_instructions_open_with_when_to_read_a_page_here(tool_set: ToolSet) -> None:
    # Claude Code and Codex show a server's instructions before the model has seen any tool.
    server.use_tools(tool_set)
    first, *rest = (server.instructions or "").splitlines()
    assert "scrape" in first and "another tool was refused" in first
    # "Do not retry blocked pages" also fit a page that only another tool was refused.
    assert "do not retry a page scrape reports as blocked" in "\n".join(rest)


async def test_the_advice_fits_any_agent() -> None:
    server.use_tools("all")
    listing = [server.instructions or "", *(t.description or "" for t in await server.list_tools())]
    named = re.findall(r"WebFetch|WebSearch|Claude|Codex|Cursor|Gemini|Grok", " ".join(listing))
    assert not named, named


def test_core_adds_batch_scrape_and_unlock_to_small_and_research_adds_batch_search() -> None:
    read = {"evidence", "scrape", "save", "search", "changes"}
    assert set(CORE_TOOLS) == {*read, "batch_scrape", "unlock"}
    assert set(RESEARCH_TOOLS) == {*CORE_TOOLS, "batch_search"}


@pytest.mark.parametrize("tool_set", ["core", "small", "research"])
async def test_a_call_to_an_unlisted_tool_explains_how_to_get_it(tool_set: ToolSet) -> None:
    assert "library_list" not in _LEAN[tool_set]
    assert "Library" in await _text("library_list", {})  # works with every tool listed

    server.use_tools(tool_set)

    with pytest.raises(ToolError) as hidden:
        await server.call_tool("library_list", {})
    with pytest.raises(ToolError) as unknown:
        await server.call_tool("no_such_tool", {})
    assert str(hidden.value) == (
        f"library_list is outside the {tool_set} tool set. Reconnect with hearth mcp --tools all."
    )
    assert str(unknown.value) == "Unknown tool: no_such_tool"


async def test_offers_schema_keeps_one_set_of_shared_fields_within_budget() -> None:
    offers = next(tool for tool in await server.list_tools() if tool.name == "offers")
    schema = offers.input_schema
    fields = schema["properties"]
    shared = {
        "destination",
        "distance_m",
        "radius_mi",
        "min_price",
        "max_price",
        "sort",
        "limit",
        "urls",
    }
    assert shared <= fields.keys()
    assert {"zip", "price_usd"}.isdisjoint(fields)
    size = len(offers.description or "") + len(
        json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    )
    # The description and compact schema share one character budget across all offer kinds.
    assert size <= 3950
    assert "value" in fields["sort"]["enum"]
    assert "31 days" in fields["end"]["description"]
    assert "landmark, city" in fields["destination"]["description"]
    assert "property_name" in fields["compare"]["description"]


@pytest.mark.parametrize("tool_set", ["core", "small", "research"])
@pytest.mark.parametrize("name", ["offers", "availability", "cars"])
async def test_offers_aliases_obey_the_connection_tool_set(name: str, tool_set: ToolSet) -> None:
    server.use_tools(tool_set)
    with pytest.raises(ToolError, match=f"outside the {tool_set} tool set"):
        await server.call_tool(name, {})


async def test_a_listed_tool_answers_the_same_in_both_sets() -> None:
    arguments: dict[str, object] = {"target": "not a target"}
    full = await _text("changes", arguments)

    server.use_tools("core")

    assert await _text("changes", arguments) == full
    assert full.startswith("Hearth could not complete this request")


@pytest.mark.parametrize("tool_set", TOOL_SETS)
def test_every_set_comes_from_the_environment_or_config_and_stays_out_of_the_fingerprint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool_set: ToolSet
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    assert Settings().mcp.tools == "core"
    (tmp_path / "config.toml").write_text(f'[mcp]\ntools = "{tool_set}"\n', encoding="utf-8")
    assert Settings().mcp.tools == tool_set
    other = "all" if tool_set != "all" else "core"
    monkeypatch.setenv("HEARTH_MCP__TOOLS", other)
    assert Settings().mcp.tools == other
    assert Settings(mcp={"tools": tool_set}).policy_hash == Settings().policy_hash
    with pytest.raises(ValidationError):
        Settings(mcp={"tools": "some"})
