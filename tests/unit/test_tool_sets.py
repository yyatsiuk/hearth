"""Tool catalogs keep their definitions and give stale prompts an actionable reply."""

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult
from pydantic import ValidationError

from hearth import mcp_server
from hearth.config import Settings
from hearth.tool_sets import ALL_INSTRUCTIONS, SMALL_TOOLS, ToolSet
from tests.support.reply_service import installed_replies

server = mcp_server.server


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


async def test_off_by_default_and_switching_back_lists_every_tool_exactly_as_before() -> None:
    assert Settings().mcp.tools == "all"
    before = await _listing()
    assert len(before) == 15
    assert {"availability", "cars"}.isdisjoint(tool["name"] for tool in before)
    assert server.instructions == ALL_INSTRUCTIONS

    server.use_tools("small")
    server.use_tools("all")

    assert await _listing() == before
    assert server.instructions == ALL_INSTRUCTIONS


async def test_the_small_set_lists_four_tools_with_their_full_set_definitions() -> None:
    full = {tool["name"]: tool for tool in await _listing()}

    server.use_tools("small")
    small = await _listing()

    assert {tool["name"] for tool in small} == set(SMALL_TOOLS)
    assert all(tool == full[tool["name"]] for tool in small)
    unlisted = set(full) - set(SMALL_TOOLS)
    named = set(re.findall(r"\b[a-z_]+\b", server.instructions or ""))
    assert not named & unlisted, named & unlisted
    assert len(server.instructions or "") < len(ALL_INSTRUCTIONS)


@pytest.mark.parametrize("tool_set", ["small", "research"])
async def test_a_call_to_an_unlisted_tool_explains_how_to_get_it(tool_set: ToolSet) -> None:
    assert "library_list" not in SMALL_TOOLS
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


async def test_the_research_set_keeps_tools_used_on_the_panels() -> None:
    full = await _listing()
    server.use_tools("research")
    retained = {
        "scrape",
        "evidence",
        "search",
        "batch_search",
        "batch_scrape",
        "changes",
        "offers",
    }
    research = await _listing()
    assert {tool["name"] for tool in research} == retained
    assert research == [tool for tool in full if tool["name"] in retained]
    assert not {tool["name"] for tool in full if tool["name"] not in retained} & set(
        re.findall(r"\b[a-z_]+\b", server.instructions or "")
    )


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
    # 3,061 before the round-2 car fixes, which were allowed to add at most 150 characters;
    # 3,164 before the housing kinds, which were allowed to add at most 350; 3,510 before the
    # product kind, which was allowed to add at most 120; 3,569 before the job kind, which was
    # allowed to add at most 170.
    assert size <= 3739
    assert "value" in fields["sort"]["enum"]
    assert "31 days" in fields["end"]["description"]
    assert "landmark, city" in fields["destination"]["description"]
    assert "property_name" in fields["compare"]["description"]


@pytest.mark.parametrize("name", ["offers", "availability", "cars"])
async def test_offers_aliases_obey_the_connection_tool_set(name: str) -> None:
    server.use_tools("small")
    with pytest.raises(ToolError, match="outside the small tool set"):
        await server.call_tool(name, {})


async def test_a_listed_tool_answers_the_same_in_both_sets() -> None:
    arguments: dict[str, object] = {"target": "not a target"}
    full = await _text("changes", arguments)

    server.use_tools("small")

    assert await _text("changes", arguments) == full
    assert full.startswith("Hearth could not complete this request")


def test_the_setting_comes_from_the_environment_or_config_and_stays_out_of_the_fingerprint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text('[mcp]\ntools = "small"\n', encoding="utf-8")
    assert Settings().mcp.tools == "small"
    monkeypatch.setenv("HEARTH_MCP__TOOLS", "all")
    assert Settings().mcp.tools == "all"
    assert Settings(mcp={"tools": "small"}).policy_hash == Settings().policy_hash
    with pytest.raises(ValidationError):
        Settings(mcp={"tools": "some"})
