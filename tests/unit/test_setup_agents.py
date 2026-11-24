import json
import tomllib
from pathlib import Path

import pytest


def test_preview_and_confirmation_are_required_for_agent_file_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hearth import setup_agents  # noqa: PLC0415

    monkeypatch.setattr(setup_agents.Agent, "detected", property(lambda agent: agent.path.exists()))
    codex = tmp_path / ".codex/config.toml"
    codex.parent.mkdir()
    codex.write_text('# keep this\n[mcp_servers.other]\ncommand = "other"\n')
    claude = tmp_path / ".claude.json"
    claude.write_text('{"mcpServers":{"hearth":{"command":"private-existing"}},"name":"existing"}')
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path / "home with spaces"))

    lines: list[str] = []

    def decline(prompt: str) -> str:
        assert lines[-1] == str(codex)
        assert "mcp_servers.hearth" in "\n".join(lines)
        return ""

    before = codex.read_bytes()
    setup_agents.offer_registration(tmp_path, lines.append, decline)
    assert codex.read_bytes() == before
    setup_agents.offer_registration(tmp_path, lines.append, lambda _: "y")
    doc = tomllib.loads(codex.read_text())
    assert doc["mcp_servers"]["other"] == {"command": "other"}
    assert doc["mcp_servers"]["hearth"]["args"] == ["mcp"]
    assert doc["mcp_servers"]["hearth"]["env"]["HEARTH_HOME"] == str(tmp_path / "home with spaces")
    assert "# keep this" in codex.read_text()
    assert "private-existing" not in "\n".join(lines)
    assert json.loads(claude.read_text())["mcpServers"]["hearth"]["command"] == "private-existing"
    described = setup_agents.registered_tool_sets(tmp_path, setup_agents.MCPSettings())
    assert described == [("Claude Code", "all"), ("Codex", "all")]
    # A person selects the research set by adding the argument to the entry.
    codex.write_text(
        codex.read_text().replace('args = ["mcp"]', 'args = ["mcp", "--tools", "research"]')
    )
    described = setup_agents.registered_tool_sets(tmp_path, setup_agents.MCPSettings())
    assert described == [("Claude Code", "all"), ("Codex", "research")]
