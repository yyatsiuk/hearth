"""Preview and add only Hearth's user-level MCP registration."""

import json
import os
import shutil
import sys
import tomllib
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass
from pathlib import Path

import tomlkit

from hearth.config import MCPSettings, hearth_home
from hearth.setup.config import ConfigFile
from hearth.setup.shell import command_line
from hearth.tools.sets import DEFAULT_TOOL_SET, TOOL_SETS


@dataclass(frozen=True)
class Agent:
    name: str
    path: Path
    command: str | None = None
    bundle: str | None = None
    folder: Path | None = None

    @property
    def detected(self) -> bool:
        return (
            self.path.exists()
            or (self.folder is not None and self.folder.is_dir())
            or (self.command is not None and shutil.which(self.command) is not None)
            or (
                sys.platform == "darwin"
                and self.bundle is not None
                and (Path("/Applications") / self.bundle).is_dir()
            )
        )


def launcher() -> Path:
    """The program that runs `hearth`, for an agent's configuration.

    Keep uv's stable launcher path, including its symlink after an upgrade. The console
    script on Windows is `hearth.exe`, but `sys.argv[0]` can lack the suffix.
    """
    path = Path(sys.argv[0]).absolute()
    if sys.platform == "win32" and path.suffix.lower() != ".exe":
        program = path.with_name(path.name + ".exe")
        if program.is_file():
            return program
    return path


def _claude_desktop(root: Path) -> tuple[Agent, ...]:
    name = "claude_desktop_config.json"
    if sys.platform == "linux":
        folder = Path(os.environ.get("XDG_CONFIG_HOME") or root / ".config") / "Claude"
        return (Agent("Claude Desktop", folder / name, "claude-desktop", folder=folder),)
    if sys.platform != "win32":
        return (
            Agent(
                "Claude Desktop",
                root / "Library/Application Support/Claude" / name,
                bundle="Claude.app",
            ),
        )
    roaming = Path(os.environ.get("APPDATA") or root / "AppData/Roaming")
    local = Path(os.environ.get("LOCALAPPDATA") or root / "AppData/Local")
    # The Microsoft Store install keeps its configuration in the package's own copy of
    # Roaming. Both locations come from secondary sources, not from Anthropic's documentation.
    folders = [
        *sorted(local.glob("Packages/Claude_*/LocalCache/Roaming/Claude")),
        roaming / "Claude",
    ]
    return tuple(Agent("Claude Desktop", f / name, folder=f) for f in folders)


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
        *_claude_desktop(root),
        Agent("Codex", codex / "config.toml", "codex"),
        Agent("Antigravity", root / ".gemini/config/mcp_config.json", "agy", "Antigravity.app"),
    )


def _entry(agent: Agent) -> dict[str, object]:
    # No --tools argument: the home's mcp.tools setting stays in charge of the default.
    entry: dict[str, object] = {"command": str(launcher()), "args": ["mcp"]}
    if agent.name == "Claude Code":
        entry["type"] = "stdio"
    if agent.name == "Codex":
        entry.update(startup_timeout_sec=15, tool_timeout_sec=150)
    if agent.name == "Antigravity":
        # It lists other tools to the model by name alone, without a description or the
        # server's instructions (antigravity.google/docs/mcp, Tool loading, 2026-12-14).
        entry["tools"] = {"scrape": {"eager": True}}
    if "HEARTH_HOME" in os.environ:
        entry["env"] = {"HEARTH_HOME": str(hearth_home())}
    return entry


def _read(config: ConfigFile, agent: Agent) -> tuple[MutableMapping[str, object], str]:
    if agent.name == "Codex":
        return config.toml(), "mcp_servers"
    try:
        # Antigravity creates its file empty.
        data = json.loads(config.original) if config.original else {}
    except (UnicodeError, ValueError):
        raise ValueError(f"Fix invalid JSON in {config.path} and retry.") from None
    if not isinstance(data, dict):
        raise ValueError(f"Use a JSON object in {config.path}.")
    return data, "mcpServers"


def _servers(doc: MutableMapping[str, object], key: str) -> MutableMapping[str, object]:
    servers = doc.get(key, {})
    if not isinstance(servers, MutableMapping):
        raise ValueError(f"Use a table or object for {key}.")
    return servers


def _yes(answer: Callable[[str], str], question: str) -> bool:
    return answer(question).strip().lower() in {"y", "yes"}


def _show_entry(agent: Agent, emit: Callable[[str], None]) -> None:
    _, key = _read(ConfigFile.read(agent.path), agent)
    preview = {key: {"hearth": _entry(agent)}}
    emit(f"Add this Hearth entry for {agent.name}?")
    emit(
        (
            tomlkit.dumps(preview) if agent.name == "Codex" else json.dumps(preview, indent=2)
        ).rstrip()
    )
    emit(str(agent.path))


def _save_registration(agent: Agent) -> None:
    config = ConfigFile.read(agent.path)
    doc, key = _read(config, agent)
    if key not in doc:
        doc[key] = {}
    _servers(doc, key)["hearth"] = _entry(agent)
    output = (
        tomlkit.dumps(doc)
        if agent.name == "Codex"
        else json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    )
    config.write(output.encode())


def _without_entry(root: Path, emit: Callable[[str], None]) -> list[Agent]:
    """The agents found here that could get an entry."""
    waiting = []
    for agent in _clients(root):
        if not agent.detected:
            continue
        try:
            doc, key = _read(ConfigFile.read(agent.path), agent)
            if "hearth" in _servers(doc, key):
                emit(f"{agent.name} already has a Hearth entry in {agent.path}.")
            else:
                waiting.append(agent)
        except (OSError, ValueError) as exc:
            emit(f"{agent.name} registration skipped. {exc}")
    return waiting


def _chosen(
    agents: list[Agent], emit: Callable[[str], None], answer: Callable[[str], str]
) -> list[Agent]:
    """One question for all of them; the exact entries only for one agent or on request."""
    if len(agents) > 1:
        emit("Hearth can be added to these agents:")
        width = max(len(agent.name) for agent in agents)
        for agent in agents:
            emit(f"  {agent.name:<{width}}  {agent.path}")
        emit(
            f"Each file gets one entry, hearth, that runs: {command_line([str(launcher()), 'mcp'])}"
        )
        said = answer("Add it to all of them? [y = yes, n = no, c = choose one by one] ")
        if said.strip().lower() not in {"c", "choose"}:
            return agents if said.strip().lower() in {"y", "yes"} else []
    chosen = []
    for agent in agents:
        _show_entry(agent, emit)
        if _yes(answer, "Save this change? [y/N] "):
            chosen.append(agent)
    return chosen


def _registered_set(entry: object, default: MCPSettings) -> str:
    if not isinstance(entry, MutableMapping):
        raise ValueError("Invalid registration")
    if entry.get("enabled") is False:
        return "disabled"
    if "url" in entry:
        return "unavailable (remote server)"
    args = entry.get("args", [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("Invalid registration arguments")
    selected = None
    for i, arg in enumerate(args):
        if arg == "--tools":
            selected = args[i + 1] if i + 1 < len(args) else ""
        elif arg.startswith("--tools="):
            selected = arg.partition("=")[2]
    if selected is not None:
        return selected if selected in TOOL_SETS else "unavailable (invalid --tools)"
    env = entry.get("env", {})
    if not isinstance(env, MutableMapping):
        raise ValueError("Invalid registration environment")
    override = env.get("HEARTH_MCP__TOOLS", os.getenv("HEARTH_MCP__TOOLS"))
    if override is not None:
        return MCPSettings.model_validate({"tools": override}).tools
    home = env.get("HEARTH_HOME")
    if isinstance(home, str) and Path(home).expanduser() != hearth_home():
        config = ConfigFile.read(Path(home).expanduser() / "config.toml")
        data = tomllib.loads((config.original or b"").decode("utf-8-sig"))
        return MCPSettings.model_validate(data.get("mcp", {})).tools
    return default.tools


def pinned_set(mcp: MCPSettings) -> str | None:
    """One line when this home's settings select a set other than the default, else None."""
    if "tools" not in mcp.model_fields_set or mcp.tools == DEFAULT_TOOL_SET:
        return None
    where = (
        "HEARTH_MCP__TOOLS"
        if "HEARTH_MCP__TOOLS" in os.environ
        else f"[mcp] tools in {hearth_home() / 'config.toml'}"
    )
    return f"{where} pins the {mcp.tools} tool set; the default is {DEFAULT_TOOL_SET}"


def registered_tool_sets(root: Path, default: MCPSettings) -> list[tuple[str, str]]:
    """Describe the user registrations supported by setup without running them."""
    result = []
    for agent in _clients(root):
        try:
            doc, key = _read(ConfigFile.read(agent.path), agent)
            servers = _servers(doc, key)
            if "hearth" in servers:
                result.append((agent.name, _registered_set(servers["hearth"], default)))
        except (OSError, ValueError):
            result.append((agent.name, "unavailable (configuration could not be read)"))
    return result


def describe_other_agents(emit: Callable[[str], None]) -> None:
    """Any MCP client can run hearth, so give the command to those setup does not know."""
    program = [str(launcher()), "mcp"]
    emit("For any other agent, add a local (stdio) MCP server named hearth that runs:")
    home = "HEARTH_HOME" in os.environ
    if sys.platform == "win32":
        # This goes into a configuration file, so without PowerShell's call operator.
        emit(command_line(program).removeprefix("& "))
        if home:
            emit(f"with the environment variable HEARTH_HOME set to {hearth_home()}")
    else:
        emit(command_line([*(["env", f"HEARTH_HOME={hearth_home()}"] if home else []), *program]))


def offer_registration(
    root: Path, emit: Callable[[str], None], answer: Callable[[str], str]
) -> None:
    waiting = _without_entry(root, emit)
    try:
        chosen = _chosen(waiting, emit, answer) if waiting else []
    except EOFError:
        return
    added = []
    for agent in chosen:
        try:
            _save_registration(agent)
            added.append(agent.name)
        except (OSError, ValueError) as exc:
            emit(f"{agent.name} registration skipped. {exc}")
    if added:
        emit(f"Added Hearth to {', '.join(added)}. Open a new session there to use it.")
    describe_other_agents(emit)
