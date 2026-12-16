from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth.mcp import server as mcp_server
from hearth.models import MapReport
from hearth.tools.requests import MapRequest
from tests.support.reply_service import installed_replies


@pytest.mark.parametrize(
    "tool,arguments,rule",
    [
        ("map", {"save_to": ".hidden/result.md"}, "hidden"),
        ("map", {"save_to": "result.csv"}, "extension"),
        ("scrape", {"save_to": ".hidden/result.md"}, "hidden"),
        ("scrape", {"save_to": "result.py"}, "extension"),
        ("scrape", {"save_to": "/hearth-outside-roots/result.md"}, "allowed root"),
        ("batch_scrape", {"out_dir": ".hidden"}, "hidden"),
        ("batch_scrape", {"out_dir": "/hearth-outside-roots"}, "allowed root"),
        ("crawl", {"out_dir": ".hidden"}, "hidden"),
        ("crawl", {"out_dir": "/hearth-outside-roots"}, "allowed root"),
    ],
)
async def test_mcp_file_refusal_is_actionable_before_any_read(
    tool: str,
    arguments: dict[str, str],
    rule: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    installed_replies(monkeypatch)  # No fixture operation can perform a read.
    payload: dict[str, object] = dict(arguments)
    payload["urls" if tool == "batch_scrape" else "url"] = (
        ["https://example-forum.com/"] if tool == "batch_scrape" else "https://example-forum.com/"
    )
    try:
        result = await mcp_server.server.call_tool(tool, payload)
    except Exception as exc:
        result = str(exc)
    assert isinstance(result, CallToolResult), result
    assert not result.is_error
    text = "\n".join(item.text for item in result.content if item.type == "text")
    assert rule in text and "Allowed" in text
    assert ".md" in text and "working directory" in text and "hidden" in text
    assert "Error executing tool" not in text


async def test_map_saves_a_document_in_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://example-forum.com/"

    async def map_report(request: MapRequest) -> MapReport:
        assert request.url == url
        return MapReport(urls=(url,), total=1, scope="/", in_scope=1)

    monkeypatch.chdir(tmp_path)
    installed_replies(monkeypatch, site_map_report=map_report)
    result = await mcp_server.server.call_tool("map", {"url": url, "save_to": "notes/urls.TXT"})
    assert isinstance(result, CallToolResult) and not result.is_error
    assert (tmp_path / "notes/urls.TXT").read_text(encoding="utf-8") == url + "\n"
