"""The files that catalogues of MCP servers and Claude Code read about hearth."""

import json
from pathlib import Path

from hearth import __version__
from hearth.setup.from_uvx import PACKAGE

ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> dict[str, object]:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_the_registry_entry_names_this_version_and_package() -> None:
    entry = _read("server.json")
    (package,) = entry["packages"]  # type: ignore[misc]
    assert entry["version"] == package["version"] == __version__
    assert package["identifier"] == PACKAGE
    assert [arg["value"] for arg in package["packageArguments"]] == ["mcp"]
    assert len(str(entry["description"])) <= 100
    # The registry looks for this in the README on PyPI to prove who owns the package.
    assert f"<!-- mcp-name: {entry['name']} -->" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_claude_code_plugin_starts_the_same_server() -> None:
    (listed,) = _read(".claude-plugin/marketplace.json")["plugins"]  # type: ignore[misc]
    folder = ROOT / listed["source"]
    manifest = json.loads((folder / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    server = json.loads((folder / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["hearth"]
    assert manifest["name"] == listed["name"]
    assert [server["command"], *server["args"]] == ["uvx", PACKAGE, "mcp"]
