from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server


@pytest.mark.parametrize(
    "tool,arguments,rule",
    [
        ("scrape", {"save_to": ".hidden/result.md"}, "hidden"),
        ("scrape", {"save_to": "result.py"}, "extension"),
        ("scrape", {"save_to": "/hearth-outside-roots/result.md"}, "allowed root"),
        ("batch_scrape", {"out_dir": ".hidden"}, "hidden"),
        ("batch_scrape", {"out_dir": "/hearth-outside-roots"}, "allowed root"),
        ("crawl", {"out_dir": ".hidden"}, "hidden"),
        ("crawl", {"out_dir": "/hearth-outside-roots"}, "allowed root"),
    ],
)
async def test_mcp_file_refusal_is_actionable_normal_result_before_transport(
    tool: str,
    arguments: dict[str, str],
    rule: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_connection() -> None:
        raise AssertionError("refused output must not start or contact the daemon")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_server, "ServiceClient", no_connection)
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
