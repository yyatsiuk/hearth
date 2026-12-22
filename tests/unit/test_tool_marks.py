"""Each tool says whether it only reads, so an agent may run the calls that do side by side."""

import os
from pathlib import Path
from typing import Any

import pytest

from hearth.daemon.tool_registry import catalog
from hearth.mcp.packaged_catalog import packaged_catalog
from hearth.output.batch import BATCH_CHARS
from hearth.tools.reply import ToolCatalog
from tests.support.session_stdio import stdio_server

# Only the fields that differ from the MCP defaults (readOnlyHint false, destructiveHint true).
_READS = {"readOnlyHint": True}
_ADDS = {"destructiveHint": False}
MARKS: dict[str, dict[str, bool]] = {
    "search": _READS,
    "batch_search": _READS,
    "evidence": _READS,
    "scrape": _READS,
    "batch_scrape": _READS,
    "outline": _READS,
    "changes": _READS,
    "library_search": _READS,
    "library_list": _READS,
    "crawl_status": _READS,
    "offers": _READS,
    # These write files, and only ever new ones.
    "save": _ADDS,
    "map": _ADDS,
    "crawl": _ADDS,
    # These can replace or delete what is there, or act for the user.
    "library_add": {},
    "library_sync": {},
    "unlock": {},
}


def _marks(tool: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in (tool.get("annotations") or {}).items() if v is not None}


@pytest.mark.parametrize("listing", [catalog, packaged_catalog], ids=["daemon", "packaged"])
def test_every_listed_tool_carries_its_mark(listing: Any) -> None:
    found: ToolCatalog = listing("all")

    assert {tool["name"]: _marks(tool) for tool in found.tools} == MARKS


async def test_the_stdio_listing_sends_the_marks_and_no_default(tmp_path: Path) -> None:
    env = {**os.environ, "HEARTH_HOME": str(tmp_path / "home"), "HEARTH_MCP__TOOLS": "all"}
    async with stdio_server(env, tmp_path) as session:
        await session.initialize()
        await session.send("notifications/initialized")
        listed = await session.request("tools/list")

    assert {tool["name"]: tool.get("annotations", {}) for tool in listed["tools"]} == MARKS


# Claude Code writes a reply over 50,000 characters or 25,000 tokens to a file instead of
# showing it, unless the tool declares its own size.
_LONG_REPLIES = {
    "scrape",
    "batch_scrape",
    "search",
    "batch_search",
    "evidence",
    "library_search",
    "changes",
}


@pytest.mark.parametrize("listing", [catalog, packaged_catalog], ids=["daemon", "packaged"])
def test_a_tool_with_long_replies_declares_their_size(listing: Any) -> None:
    sizes = {
        tool["name"]: size
        for tool in listing("all").tools
        if (size := (tool.get("_meta") or {}).get("anthropic/maxResultSizeChars"))
    }

    assert set(sizes) == _LONG_REPLIES
    # A full batch, and a page read at the same length under its header, fit inside it.
    assert min(sizes.values()) >= BATCH_CHARS + 2_000


async def test_the_stdio_listing_sends_the_reply_size(tmp_path: Path) -> None:
    env = {**os.environ, "HEARTH_HOME": str(tmp_path / "home"), "HEARTH_MCP__TOOLS": "all"}
    async with stdio_server(env, tmp_path) as session:
        await session.initialize()
        await session.send("notifications/initialized")
        listed = await session.request("tools/list")

    declared = {
        tool["name"]
        for tool in listed["tools"]
        if "anthropic/maxResultSizeChars" in tool.get("_meta", {})
    }
    assert declared == _LONG_REPLIES
