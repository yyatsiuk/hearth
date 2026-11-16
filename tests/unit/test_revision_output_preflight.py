from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.config import PolicySettings, Settings
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_review_service import service_client


@pytest.mark.parametrize("tool", ["scrape", "batch_scrape", "crawl"])
async def test_mcp_existing_file_is_refused_before_transport(
    tool: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "article.md"
    target.write_text("User content")
    calls: list[str] = []

    def no_connection() -> None:
        calls.append("transport")
        raise ValueError("unexpected transport")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_server, "ServiceClient", no_connection)
    payload: dict[str, object] = {"url": "https://example-forum.com/"}
    if tool == "scrape":
        payload["save_to"] = str(target)
    else:
        payload["out_dir"] = str(target)
        if tool == "batch_scrape":
            payload = {"urls": [payload["url"]], "out_dir": str(target)}
    result = await mcp_server.server.call_tool(tool, payload)
    assert calls == []
    assert isinstance(result, CallToolResult) and not result.is_error
    text = "\n".join(item.text for item in result.content if item.type == "text")
    assert "MCP cannot overwrite" in text and "new" in text
    assert "[Errno" not in text
    assert target.read_text() == "User content"


@pytest.mark.parametrize("kind", ["existing", "directory", "parent_file"])
async def test_daemon_rejects_unwritable_target_before_scraping(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "article.md"
    if kind == "directory":
        target.mkdir()
    else:
        target.write_text("User content")
    destination = target / "child.md" if kind == "parent_file" else target
    url = "https://example.com/"
    engine = FakeEngine({url: page(url)})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post(
            "/v1/scrape", json={"cwd": str(tmp_path), "url": url, "save_to": str(destination)}
        )
    assert engine.visited == []
    assert response.status_code == 400
    assert "[Errno" not in response.text
    assert "output" in response.text.lower()
