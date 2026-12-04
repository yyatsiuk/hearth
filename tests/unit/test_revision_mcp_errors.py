import asyncio
import os
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from hearth.config import Settings
from hearth.daemon import client as daemon_client
from hearth.mcp import server as mcp_server
from hearth.tools.service_errors import DaemonUnavailable


@pytest.mark.parametrize("kind", ["typed", "daemon_stderr"])
async def test_policy_startup_errors_do_not_expose_local_details(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy_path = Path(os.environ["HEARTH_POLICY_FILE"])
    await asyncio.to_thread(policy_path.write_text, "[[policy]\n")

    async def unavailable() -> None:
        if kind == "typed":
            Settings()
            raise AssertionError("invalid policy must stop startup")
        # _startup_error returns the daemon's stderr without structured exception types.
        raise DaemonUnavailable(
            f"Invalid hearth config: Cannot load machine policy from {policy_path}: "
            "invalid TOML or UTF-8"
        )

    monkeypatch.setattr(daemon_client, "ensure_running", unavailable)
    result = await mcp_server.server.call_tool("scrape", {"url": "https://example-forum.com/"})
    assert isinstance(result, CallToolResult) and not result.is_error
    text = "\n".join(item.text for item in result.content if item.type == "text")
    assert "Hearth could not complete this request:" in text
    assert str(policy_path) not in text
    assert "Allowed output" not in text and "Choose a new output path" not in text
    assert "policy" in text.lower() if kind == "typed" else "daemon" in text.lower()
