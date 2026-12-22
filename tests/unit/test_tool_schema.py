import copy
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from hearth.daemon.tool_handlers import _CONNECTED_BROWSER
from hearth.mcp import server as mcp_server
from hearth.tools.schema import lean_schema
from tests.support.reply_service import installed_replies


def test_annotations_and_restatements_go_and_what_a_validator_checks_stays() -> None:
    bound = {"anyOf": [{"type": "integer"}, {"type": "null"}]}
    schema = {
        "title": "scrapeArguments",
        "type": "object",
        "required": ["url"],
        "properties": {
            "url": {"title": "Url", "type": "string"},
            # Parameters named like the dropped keywords are parameters, not annotations.
            "title": {"title": "Title", "type": "string", "default": "x"},
            "default": {
                "anyOf": [{"minimum": 0, "type": "integer"}, {"type": "null"}],
                "default": None,
                "title": "Default",
            },
            "mode": {"default": "main", "enum": ["main", "full"], "title": "Mode"},
            "fresh": {"default": False, "title": "Fresh", "type": "boolean"},
            "top": {"default": 0, "maximum": 5, "minimum": 0, "type": "integer"},
            "urls": {
                "anyOf": [
                    {"items": {"title": "Item", "type": "string"}, "maxItems": 5, "type": "array"},
                    {"type": "null"},
                ],
                "default": None,
            },
            "time_range": {
                "anyOf": [{"enum": ["day", "week"], "type": "string"}, {"type": "null"}],
                "default": None,
            },
            # null is not "left out" here: the default is 6, so the pair stays.
            "wait": {"anyOf": [{"type": "number"}, {"type": "null"}], "default": 6},
            # Only an argument's own pair goes; a null inside a value is part of the value.
            "years": {
                "anyOf": [{"prefixItems": [bound, bound], "type": "array"}, {"type": "null"}],
                "default": None,
            },
        },
    }
    before = copy.deepcopy(schema)

    assert lean_schema(schema) == {
        "type": "object",
        "required": ["url"],
        "properties": {
            "url": {"type": "string"},
            "title": {"type": "string", "default": "x"},
            "default": {"minimum": 0, "type": "integer"},
            "mode": {"default": "main", "enum": ["main", "full"]},
            "fresh": {"type": "boolean"},
            "top": {"maximum": 5, "minimum": 0, "type": "integer"},
            "urls": {"items": {"type": "string"}, "maxItems": 5, "type": "array"},
            "time_range": {"enum": ["day", "week"]},
            "wait": {"anyOf": [{"type": "number"}, {"type": "null"}], "default": 6},
            "years": {"prefixItems": [bound, bound], "type": "array"},
        },
    }
    assert schema == before


async def test_listed_tools_are_lean_and_calls_still_validate_against_the_full_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    listed = await mcp_server.server.list_tools()

    assert {tool.name for tool in listed} >= {"scrape", "search", "evidence", "changes", "map"}
    for tool in listed:
        text = json.dumps(tool.input_schema)
        assert '"title"' not in text, tool.name  # no hearth parameter is named title
        assert '"default": null' not in text, tool.name
        assert tool.input_schema["type"] == "object"
    scrape = next(tool for tool in listed if tool.name == "scrape")
    assert scrape.input_schema["required"] == ["url"]
    assert scrape.input_schema["properties"]["max_chars"]["default"] > 0
    assert "save_to" not in scrape.input_schema["properties"]  # Only the command line passes it.
    # The schema a call is checked against is the one pydantic wrote, untouched: it still
    # takes an explicit null, and still refuses what the full schema refuses.
    arguments = {"url": "https://example.com", "max_chars": 0, "save_to": None, "offset": None}
    with pytest.raises(ToolError, match="max_chars") as refused:
        await mcp_server.server.call_tool("scrape", arguments)
    assert "save_to" not in str(refused.value) and "offset" not in str(refused.value)


def test_the_signed_in_browser_is_described_only_where_it_is_switched_on() -> None:
    # Default settings: connected_browser.allow_mcp is off.
    assert "switched off in this install" in _CONNECTED_BROWSER
    assert len(_CONNECTED_BROWSER) < 100


async def test_evidence_help_names_both_read_clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    tools = await mcp_server.server.list_tools()
    help_text = next(tool.description for tool in tools if tool.name == "evidence")
    assert help_text and "after the search" in help_text
    assert "with urls: after the request arrives" in help_text
