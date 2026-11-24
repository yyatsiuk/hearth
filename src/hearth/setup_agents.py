"""Preview and add only Hearth's user-level MCP registration."""

import json
import os
import shutil
import sys
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from hearth.config import hearth_home
from hearth.setup_config import ConfigFile


@dataclass(frozen=True)
class Agent:
    name: str
    path: Path
    command: str | None = None
    bundle: str | None = None

    @property
    def detected(self) -> bool:
        return (
            self.path.exists()
            or (self.command is not None and shutil.which(self.command) is not None)
            or (
                sys.platform == "darwin"
                and self.bundle is not None
                and (Path("/Applications") / self.bundle).is_dir()
            )
        )


def _clients(root: Path) -> tuple[Agent, ...]:
    codex = Path(os.environ.get("CODEX_HOME") or root / ".codex").expanduser()
    claude = (
        Path(os.environ["CLAUDE_CONFIG_DIR"]).expanduser()
        if "CLAUDE_CONFIG_DIR" in os.environ
        else root
    )
    return (
        Agent("Claude Code", claude / ".claude.json", "claude"),
        Agent("Cursor", root / ".cursor/mcp.json", "cursor", "Cursor.app"),
        Agent(
            "Claude Desktop",
            root / "Library/Application Support/Claude/claude_desktop_config.json",
            bundle="Claude.app",
        ),
        Agent("Codex", codex / "config.toml", "codex"),
    )


def _entry(agent: Agent) -> dict[str, object]:
    # Keep uv's stable launcher path, including its symlink after an upgrade.
    entry: dict[str, object] = {"command": str(Path(sys.argv[0]).absolute()), "args": ["mcp"]}
    if agent.name == "Claude Code":
        entry["type"] = "stdio"
    if agent.name == "Codex":
        entry.update(startup_timeout_sec=15, tool_timeout_sec=150)
    if "HEARTH_HOME" in os.environ:
        entry["env"] = {"HEARTH_HOME": str(hearth_home().resolve())}
    return entry


def _add(config: ConfigFile, agent: Agent, entry: dict[str, object]) -> tuple[bytes, str] | None:
    if agent.name == "Codex":
        doc = config.toml()
        if not _insert(doc, "mcp_servers", entry):
            return None
        return doc.as_string().encode(), tomlkit.dumps({"mcp_servers": {"hearth": entry}})
    try:
        data = json.loads(config.original) if config.original is not None else {}
    except (UnicodeError, ValueError):
        raise ValueError(f"Fix invalid JSON in {config.path} and retry.") from None
    if not isinstance(data, dict):
        raise ValueError(f"Use a JSON object in {config.path}.")
    if not _insert(data, "mcpServers", entry):
        return None
    return (
        (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode(),
        json.dumps({"mcpServers": {"hearth": entry}}, indent=2, ensure_ascii=False),
    )


def _insert(doc: MutableMapping[str, object], key: str, entry: dict[str, object]) -> bool:
    if key not in doc:
        doc[key] = {}
    servers = doc[key]
    if not isinstance(servers, MutableMapping):
        raise ValueError(f"Use a table or object for {key}.")
    if "hearth" in servers:
        return False
    servers["hearth"] = entry
    return True


def offer_registration(
    root: Path, emit: Callable[[str], None], answer: Callable[[str], str] | None
) -> None:
    found = [agent for agent in _clients(root) if agent.detected]
    if not found:
        emit("Agent connection is optional. Configure your MCP client to run hearth mcp.")
    for agent in found:
        try:
            config = ConfigFile.read(agent.path)
            change = _add(config, agent, _entry(agent))
            if change is None:
                emit(f"{agent.name} already has a Hearth entry in {agent.path}.")
                continue
            content, preview = change
            emit(f"Add this Hearth entry for {agent.name}?")
            emit(preview.rstrip())
            emit(str(agent.path))
            if answer is not None and answer("Save this change? [y/N] ").strip().lower() in {
                "y",
                "yes",
            }:
                config.write(content)
                emit(f"Registered Hearth for {agent.name}. Open a new agent session.")
        except EOFError:
            return
        except (OSError, ValueError) as exc:
            emit(f"{agent.name} registration skipped. {exc}")
