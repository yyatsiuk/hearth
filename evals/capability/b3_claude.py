"""Docker argv for a benchmark 3 Claude arm. The model, prompt and turn cap stay shared."""

import json
import re
from pathlib import Path

from evals.capability.commands import CC, Pins
from evals.capability.container_lease import LABEL
from evals.capability.containers import PROXY, shell_flags
from evals.capability.playwright_arm import playwright_launch_args

_HOST_ARMS = frozenset({"cc_hearth3", "cc_hearth_public", "cc_playwright_ext", "cc_crawl4ai"})
_PROXY_BYPASS = "capbench-mcp,capbench-crawl4ai"


def _image(arm: str, pins: Pins) -> str:
    image = {"cc_wigolo": pins.wigolo_image, "cc_playwright": pins.playwright_image}.get(
        arm, pins.image
    )
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("pin the built Docker image by its immutable image ID")
    return image


def _mcp_flags(arm: str, servers: dict[str, object], pins: Pins) -> list[str]:
    if arm == "cc_crawl4ai":
        if not pins.mcp_config:
            raise ValueError("Crawl4AI MCP config must be a file")
        return [
            "--allowedTools",
            "mcp__crawl4ai__*",
            "--mcp-config",
            "/run/secrets/crawl4ai-mcp.json",
        ]
    if not servers:
        return []
    allowed = ",".join(f"mcp__{name}__*" for name in servers)
    return ["--allowedTools", allowed, "--mcp-config", json.dumps({"mcpServers": servers})]


def _bridge_url(pins: Pins) -> str:
    if not pins.mcp_url.startswith("http://capbench-mcp:"):
        raise ValueError("host MCP URL must use the capbench-mcp alias")
    return pins.mcp_url


def _servers(arm: str, pins: Pins) -> dict[str, object]:
    if arm == "cc_default":
        return {}
    if arm in {"cc_hearth3", "cc_hearth_public"}:
        return {"hearth": {"type": "http", "url": _bridge_url(pins)}}
    if arm == "cc_playwright_ext":
        return {"playwright": {"type": "http", "url": _bridge_url(pins)}}
    if arm == "cc_wigolo":
        return {
            "wigolo": {
                "command": "wigolo",
                "args": [],
                # Its browser takes no HTTPS_PROXY (browser-pool.js strips it); without these
                # two its page loads failed name resolution behind the bench proxy.
                "env": {
                    "WIGOLO_STEALTH": "off",
                    "WIGOLO_TLS_TIER": "off",
                    "PROXY_URL": PROXY,
                    "USE_PROXY": "true",
                },
            }
        }
    if arm == "cc_playwright":
        return {"playwright": {"command": "playwright-mcp", "args": playwright_launch_args()}}
    if arm == "cc_crawl4ai":
        return {}
    raise ValueError(f"unknown arm {arm}")


def _secret_mounts(arm: str, pins: Pins) -> tuple[str, ...]:
    if arm != "cc_crawl4ai":
        return ()
    if not pins.mcp_env or not pins.mcp_config:
        raise ValueError("Crawl4AI token must be passed through a 0600 env file")
    env = str(Path(pins.mcp_env).resolve())
    config = str(Path(pins.mcp_config).resolve())
    return (
        "--env-file",
        env,
        "--mount",
        f"type=bind,src={config},dst=/run/secrets/crawl4ai-mcp.json,readonly",
    )


def claude_docker(arm: str, pins: Pins, prompt: str, shared: Path | None) -> list[str]:
    bypass: tuple[str, ...] = ()
    if arm in _HOST_ARMS:
        bypass = (f"--env=NO_PROXY={_PROXY_BYPASS}", f"--env=no_proxy={_PROXY_BYPASS}")
    mount: tuple[str, ...] = ()
    if shared is not None:
        path = str(shared.resolve())
        mount = ("--mount", f"type=bind,src={path},dst={path}")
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
        *bypass,
        *mount,
        *_secret_mounts(arm, pins),
        _image(arm, pins),
        *CC,
        "--tools",
        # A tool arm reads the web only through its tool, as in benchmark 1: with the built-in
        # fetch beside it, the agent mostly never called the tool (first scored set, R1).
        "default" if arm == "cc_default" else "Read",
        "--permission-mode",
        "auto",
        *_mcp_flags(arm, _servers(arm, pins), pins),
        "--",
        prompt,
    ]
