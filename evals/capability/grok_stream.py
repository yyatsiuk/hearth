"""What the pinned Cursor agent's stream leaves out, and how its MCP calls are named.

Seen at the benchmark 3 pilot (2026-12-11, agent 2026.12.10-878bda3): the stream-json init event
carries no MCP server list, and every MCP call is a `mcpToolCall` whose server and tool sit in its
arguments. The run's own `mcp list` answers which servers were ready.
"""

import re
import subprocess
from typing import Any

from evals.capability.grok import GROK
from evals.capability.isolation import Session

_LINE = re.compile(r"^\s*([\w.-]+):\s*(\w+)")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_READY = frozenset({"ready", "connected"})


def ready_servers(listing: str) -> tuple[str, ...]:
    """Server names `mcp list` reports ready, in its order."""
    found = (_LINE.match(_ANSI.sub("", line)) for line in listing.splitlines())
    return tuple(m[1] for m in found if m and m[2].lower() in _READY)


def listed_servers(session: Session, agent: list[str] | None = None) -> tuple[str, ...]:
    """Ask the agent CLI, in the run's own home, which MCP servers it can reach. No model call.
    A failed listing reports none, so a required server reads as not connected."""
    try:
        done = subprocess.run(  # noqa: S603 -- the pinned agent binary, fixed arguments
            [*(agent or [str(GROK)]), "mcp", "list"],
            cwd=session.cwd,
            env=session.env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return ()
    return ready_servers(done.stdout) if done.returncode == 0 else ()


def tool_name(key: str, value: dict[str, Any]) -> str:
    """`mcp__<server>__<tool>` for an MCP call, as Claude names it; otherwise the event key."""
    name = key.removesuffix("ToolCall")
    args = value.get("args")
    if name != "mcp" or not isinstance(args, dict):
        return name
    server, tool = args.get("providerIdentifier"), args.get("name")
    if isinstance(server, str) and isinstance(tool, str) and server and tool:
        # The model calls the same tool as `scrape` in one run and `hearth-scrape` in the next.
        for joint in ("-", "_"):
            tool = tool.removeprefix(server + joint)
        return f"mcp__{server}__{tool}"
    return name


def tool_input(key: str, value: dict[str, Any]) -> object:
    """The arguments the tool itself received: an MCP call nests them one level down."""
    args = value.get("args")
    if key == "mcpToolCall" and isinstance(args, dict):
        return args.get("args")
    return args
