import copy
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from hearth import mcp_server
from hearth.daemon.tool_handlers import _CONNECTED_BROWSER
from hearth.tool_schema import lean_schema
from tests.support.reply_service import installed_replies


def test_annotations_go_and_what_a_validator_checks_stays() -> None:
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
            "urls": {
                "anyOf": [
                    {"items": {"title": "Item", "type": "string"}, "maxItems": 5, "type": "array"},
                    {"type": "null"},
                ],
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
            "default": {"anyOf": [{"minimum": 0, "type": "integer"}, {"type": "null"}]},
            "mode": {"default": "main", "enum": ["main", "full"]},
            "fresh": {"default": False, "type": "boolean"},
            "urls": {
                "anyOf": [
                    {"items": {"type": "string"}, "maxItems": 5, "type": "array"},
                    {"type": "null"},
                ]
            },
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
    assert {"type": "null"} in scrape.input_schema["properties"]["save_to"]["anyOf"]
    # The schema a call is checked against is the one pydantic wrote, untouched.
    with pytest.raises(ToolError, match="max_chars"):
        await mcp_server.server.call_tool("scrape", {"url": "https://example.com", "max_chars": 0})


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
