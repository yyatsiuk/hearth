"""Argument vectors shared by pre-freeze probes, dry runs, and the five arms."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from evals.capability.container_lease import LABEL
from evals.capability.containers import shell_flags
from evals.capability.isolation import CLAUDE, CODEX, SONNET, machine_policy

ARMS = ("cc_builtin", "cc_hearth", "cc_shell", "cx_builtin", "cx_hearth")
CORE = ("batch_scrape", "changes", "evidence", "scrape", "search")
PROMPT = (
    "Answer using the web tools you have. Do not answer from memory. End with one line "
    "starting `ANSWER:`. If you could not find or read the source, write `ANSWER: NOT READ` "
    "and one sentence saying why."
)
CC = [
    "-p",
    "--setting-sources",
    "",
    "--disable-slash-commands",
    "--strict-mcp-config",
    "--no-session-persistence",
    "--verbose",
    "--output-format",
    "stream-json",
    "--model",
    SONNET,
    "--max-turns",
    "25",
]
CX = [
    "exec",
    "--ignore-user-config",
    "--ignore-rules",
    "--ephemeral",
    "--skip-git-repo-check",
    "-s",
    "read-only",
    "--disable",
    "shell_tool",
    "--disable",
    "unified_exec",
    "--disable",
    "apps",
    "--enable",
    "skip_host_skill_discovery",
    "--json",
]


@dataclass(frozen=True)
class Pins:
    model: str
    effort: str
    image: str
    mode: str = "live"
    fetch: str = "WebFetch"
    network: str = "capbench-shell"


def server(runtime: Path, home: Path) -> dict[str, object]:
    return {
        "command": str(runtime / "source/.venv/bin/hearth"),
        "args": ["mcp", "--tools", "core"],
        "env": {
            "HEARTH_HOME": str(home),
            **({"HEARTH_POLICY_FILE": str(path)} if (path := machine_policy()) else {}),
            "HEARTH_SEARCH__MIN_INTERVAL_S": "21",
            "HEARTH_CONNECTED_BROWSER__ALLOW_MCP": "false",
        },
    }


def settings(key: str, value: object) -> list[str]:
    return ["-c", f"{key}={json.dumps(value)}"]


def command(arm: str, runtime: Path, home: Path, pins: Pins, prompt: str) -> list[str]:
    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm}")
    if arm == "cc_shell":
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", pins.image):
            raise ValueError("pin the built Docker image by its immutable image ID")
        return [
            "docker",
            "run",
            "--rm",
            "-i",
            "--init",
            "--name",
            pins.network.replace("capbench-shell", "capbench-arm", 1),
            "--label",
            f"{LABEL}={pins.network.removeprefix('capbench-shell-')}",
            *shell_flags(pins.network),
            pins.image,
            *CC,
            "--tools",
            "default",
            "--permission-mode",
            "dontAsk",
            "--disallowedTools",
            "RemoteTrigger,CronCreate,CronDelete,CronList,PushNotification,SendMessage",
            "--allowedTools",
            "Bash,Read,Write,Edit,WebSearch,WebFetch,Agent",
            "--",
            prompt,
        ]
    if arm.startswith("cc"):
        mcp = {"hearth": server(runtime, home)} if arm == "cc_hearth" else {}
        names = "Read" if mcp else "Read,WebSearch," + pins.fetch
        allowed = "Read,mcp__hearth__*" if mcp else names.replace("Agent", "Agent(web-fetch)")
        return [
            str(CLAUDE),
            *CC,
            "--restricted",
            "--permission-mode",
            "dontAsk",
            "--tools",
            names,
            "--allowedTools",
            allowed,
            "--mcp-config",
            json.dumps({"mcpServers": mcp}),
            "--",
            prompt,
        ]
    args = [
        str(CODEX),
        *CX,
        "-m",
        pins.model,
        *settings("model_reasoning_effort", pins.effort),
        *settings("web_search", pins.mode if arm == "cx_builtin" else "disabled"),
    ]
    if arm == "cx_hearth":
        conf = server(runtime, home)
        for key in ("command", "args"):
            args.extend(settings(f"mcp_servers.hearth.{key}", conf[key]))
        env = conf["env"]
        assert isinstance(env, dict)
        for key, val in env.items():
            args.extend(settings("mcp_servers.hearth.env." + key, val))
        args.extend(settings("mcp_servers.hearth.tool_timeout_sec", 150))
        args.extend(settings("mcp_servers.hearth.required", True))
        args.extend(settings("mcp_servers.hearth.default_tools_approval_mode", "approve"))
    return [*args, "--", prompt]
