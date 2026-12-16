"""On Windows the stdio server runs on the SDK alone; a session that outlived an update says so."""

from concurrent.futures import Future
from unittest.mock import AsyncMock

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.types import TextContent

from hearth.mcp import server as module
from tests.support.platform import WINDOWS


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module.sys, "platform", "win32")


def test_only_windows_goes_without_the_drain(monkeypatch: pytest.MonkeyPatch) -> None:
    assert module._supports_stdin_diversion() is not WINDOWS
    monkeypatch.setattr(module.sys, "platform", "win32")
    assert module._supports_stdin_diversion() is False


@pytest.mark.usefixtures("windows")
async def test_windows_serves_stdio_through_the_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    sdk = AsyncMock()
    monkeypatch.setattr(MCPServer, "run_stdio_async", sdk)
    monkeypatch.setattr(module, "_draining_stdio", lambda: pytest.fail("the drain was started"))
    await module._Server("t").run_stdio_async()
    sdk.assert_awaited_once()


@pytest.mark.usefixtures("windows")
def test_the_poll_reader_refuses_to_start_on_windows() -> None:
    with pytest.raises(NotImplementedError):
        module._Stdin(None, 0)  # type: ignore[arg-type]


@pytest.mark.usefixtures("windows")
async def test_a_call_after_an_update_gets_the_could_not_follow_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaded: Future[str] = Future()
    loaded.set_result("outdated")
    monkeypatch.setattr(module.session_build, "start", lambda: loaded)
    monkeypatch.setattr(module, "restart_notice", lambda: "this server is stopping")
    result = await module._Server("t").call_tool("scrape", {})
    assert result.content == [TextContent(type="text", text=module._OUTDATED)]
    assert "Reconnect hearth" in module._OUTDATED
