"""Argument vectors shared by pre-freeze probes, dry runs, and benchmark arms."""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from evals.capability.container_lease import LABEL
from evals.capability.containers import shell_flags
from evals.capability.grok import GROK, MODEL
from evals.capability.isolation import CLAUDE, CODEX, SONNET, machine_policy
from evals.capability.mcp_bridge import StdioSpec
from evals.capability.playwright_arm import (  # noqa: F401 -- re-exported for arm tests
    extension_argv,
    extension_env,
    playwright_launch_args,
)

ARMS = ("cc_builtin", "cc_hearth", "cc_shell", "cx_builtin", "cx_hearth")
# cc_hearth_public and cc_hearth_installed are cc_hearth3 and cc_hearth_added with the
# connected browser off: hearth as shipped ("installed hearth and changed nothing").
B3_CC_HEARTH = ("cc_hearth3", "cc_hearth_added", "cc_hearth_public", "cc_hearth_installed")
CONNECTED_HEARTH = frozenset({"cc_hearth3", "cc_hearth_added", "cx_hearth3", "gk_hearth"})
B3_ARMS = (
    "cc_default",
    *B3_CC_HEARTH,
    "cc_wigolo",
    "cc_playwright",
    "cc_playwright_ext",
    "cc_crawl4ai",
    "cc_tavily",
    "cc_pagesift",
    "gk_default",
    "gk_hearth",
    "cx_default",
    "cx_hearth3",
)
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
    grok_approval: str = "auto-review"
    mcp_url: str = ""
    mcp_token: str = field(default="", repr=False)
    wigolo_image: str = ""
    playwright_image: str = ""
    tavily_image: str = ""
    pagesift_image: str = ""
    mcp_config: str = ""
    mcp_env: str = ""
    searxng_url: str = ""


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


def command(
    arm: str,
    runtime: Path,
    home: Path,
    pins: Pins,
    prompt: str,
    shared: Path | None = None,
) -> list[str]:
    if arm in ARMS:
        return _benchmark1(arm, runtime, home, pins, prompt)
    if arm in B3_ARMS:
        return _benchmark3(arm, runtime, home, pins, prompt, shared)
    raise ValueError(f"unknown arm {arm}")


def _benchmark1(arm: str, runtime: Path, home: Path, pins: Pins, prompt: str) -> list[str]:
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


def hearth_server(runtime: Path, home: Path, *, connected: bool) -> dict[str, object]:
    conf = server(runtime, home)
    env = conf["env"]
    assert isinstance(env, dict)
    flag = "true" if connected else "false"
    return {
        **conf,
        "env": {
            **env,
            "HEARTH_CONNECTED_BROWSER__ALLOW_MCP": flag,
            # A strict boolean refuses the text "true", and hearth then cannot start its daemon.
            # The section as JSON decodes to a real boolean.
            "HEARTH_CONNECTED_ANY_SITE": json.dumps({"enabled": connected}),
        },
    }


def hearth_stdio(runtime: Path, home: Path, *, connected: bool) -> StdioSpec:
    conf = hearth_server(runtime, home, connected=connected)
    env = conf["env"]
    args = conf["args"]
    assert isinstance(env, dict) and isinstance(args, list)
    return StdioSpec(str(conf["command"]), tuple(args), {str(k): str(v) for k, v in env.items()})


def grok_approval_label(pins: Pins) -> str:
    if pins.grok_approval == "auto-review":
        return "auto-review"
    if pins.grok_approval == "force":
        return "every prompt approved"
    raise ValueError("grok_approval must be auto-review or force")


def write_grok_mcp(home: Path, runtime: Path, hearth_home: Path) -> None:
    folder = home / ".cursor"
    folder.mkdir(parents=True, exist_ok=True)
    conf = hearth_server(runtime, hearth_home, connected=True)
    (folder / "mcp.json").write_text(json.dumps({"mcpServers": {"hearth": conf}}) + "\n")


def _grok(arm: str, pins: Pins, workspace: Path | None) -> list[str]:
    approval = "--auto-review" if grok_approval_label(pins) == "auto-review" else "--force"
    if workspace is None:
        raise ValueError("Grok needs an empty workspace")
    argv = [
        str(GROK),
        "agent",
        "--print",
        "--output-format",
        "stream-json",
        "--trust",
        "--sandbox",
        "enabled",
        "--model",
        MODEL,
        approval,
        "--workspace",
        str(workspace),
    ]
    if arm == "gk_hearth":
        argv.append("--approve-mcps")
    return argv


def _codex_mcp(conf: dict[str, object]) -> list[str]:
    args: list[str] = []
    for key in ("command", "args"):
        args.extend(settings(f"mcp_servers.hearth.{key}", conf[key]))
    env = conf["env"]
    assert isinstance(env, dict)
    for key, val in env.items():
        args.extend(settings("mcp_servers.hearth.env." + key, val))
    args.extend(settings("mcp_servers.hearth.tool_timeout_sec", 150))
    args.extend(settings("mcp_servers.hearth.required", True))
    args.extend(settings("mcp_servers.hearth.default_tools_approval_mode", "approve"))
    return args


def _codex3(arm: str, runtime: Path, home: Path, pins: Pins, prompt: str) -> list[str]:
    args = [
        str(CODEX),
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--skip-git-repo-check",
        "--json",
        "-m",
        pins.model,
    ]
    if arm == "cx_hearth3":
        args.extend(_codex_mcp(hearth_server(runtime, home, connected=True)))
    return [*args, "--", prompt]


def _benchmark3(
    arm: str,
    runtime: Path,
    home: Path,
    pins: Pins,
    prompt: str,
    shared: Path | None,
) -> list[str]:
    if arm.startswith("cc_"):
        from evals.capability.b3_claude import claude_docker  # noqa: PLC0415

        return claude_docker(arm, pins, prompt, shared)
    if arm.startswith("gk_"):
        return _grok(arm, pins, shared)
    return _codex3(arm, runtime, home, pins, prompt)
