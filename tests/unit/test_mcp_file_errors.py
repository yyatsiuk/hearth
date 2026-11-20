from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.daemon.schemas import MapRequest
from hearth.models import MapReport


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


async def test_map_saves_a_document_in_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://example-forum.com/"

    class Client:
        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def map_report(self, request: MapRequest) -> MapReport:
            assert request.url == url
            return MapReport(urls=(url,), total=1, scope="/", in_scope=1)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_server, "ServiceClient", Client)
    result = await mcp_server.server.call_tool("map", {"url": url, "save_to": "notes/urls.TXT"})
    assert isinstance(result, CallToolResult) and not result.is_error
    assert (tmp_path / "notes/urls.TXT").read_text() == url + "\n"
