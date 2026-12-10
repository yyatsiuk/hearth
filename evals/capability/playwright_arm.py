"""Playwright MCP arguments taken from @playwright/mcp@0.0.86 --help."""

import json
import os
from pathlib import Path

from evals.capability.containers import PROXY
from evals.capability.mcp_bridge import MCP_ALIAS

# Launch mode has no display in the container. Telemetry labels this headless chromium.
LAUNCH_LABEL = "headless chromium"


def playwright_launch_args() -> list[str]:
    return [
        "--browser",
        "chromium",
        "--headless",
        "--no-sandbox",
        "--proxy-server",
        PROXY,
    ]


def extension_argv(profile_dir: str) -> list[str]:
    """Stdio server. The bridge publishes it; --port would be a second transport."""
    if not profile_dir or profile_dir in {".", ".."} or "/" in profile_dir or "\\" in profile_dir:
        raise ValueError("expected a Chrome profile directory name")
    hosts = f"{MCP_ALIAS},localhost,127.0.0.1"
    return [
        "npx",
        "--yes",
        "@playwright/mcp@0.0.86",
        "--extension",
        "--profile-dir-name",
        profile_dir,
        "--allowed-hosts",
        hosts,
        "--background",
    ]


def extension_env(source: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ if source is None else source
    path = env.get("CAPBENCH_PLAYWRIGHT_EXTENSION_TOKEN_FILE", "")
    if not path:
        raise ValueError("Playwright extension token file is not configured")
    token = Path(path).read_text().strip()
    if not token or any(char in token for char in "\n\r\x00"):
        raise ValueError("Playwright extension token file must hold one line")
    return {"PLAYWRIGHT_MCP_EXTENSION_TOKEN": token}


def profile_directory(local_state: Path, name: str = "capbench") -> str:
    """Directory name of the Chrome profile with this display name. No other profile."""
    payload = json.loads(local_state.read_bytes())
    cache = payload.get("profile", {}).get("info_cache", {})
    if not isinstance(cache, dict):
        raise ValueError("Chrome Local State has no profile cache")
    found = [
        directory
        for directory, info in cache.items()
        if isinstance(info, dict) and info.get("name") == name and "/" not in directory
    ]
    if len(found) != 1 or not isinstance(found[0], str):
        raise ValueError(f"no Chrome profile named {name}")
    return found[0]
