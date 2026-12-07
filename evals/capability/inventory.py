"""Validate the tools actually advertised on this invocation, including nested Codex tools."""

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from evals.capability.commands import CORE
from evals.capability.invalid import InvalidRun
from evals.capability.isolation import SONNET
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

MANIFEST = Path(__file__).with_name("inventory.json")
READER_NAME = re.compile(r"\bhearth\b|mcp__hearth", re.I)
type Data = dict[str, Any]


class HearthStartupError(ValueError):
    def __init__(self, tag: str) -> None:
        super().__init__(f"hearth inventory failure ({tag})")
        self.tag = tag


def claude_catalog(init: Data, *, hearth_arm: bool = False) -> Data:
    disconnected = [s["name"] for s in init["mcp_servers"] if s.get("status") != "connected"]
    if disconnected and not (hearth_arm and disconnected == ["hearth"]):
        raise ValueError("disconnected MCP server in agent initialization")
    if any(p.get("path") != "builtin" for p in init["plugins"]):
        raise ValueError("external Claude plugin")
    return {
        **({"disconnected": disconnected} if disconnected else {}),
        "tools": sorted(init["tools"]),
        "skills": sorted(init["skills"]),
        "plugins": sorted(p["name"] for p in init["plugins"]),
        "agents": sorted(init["agents"]),
        "servers": sorted(s["name"] for s in init["mcp_servers"] if s["status"] == "connected"),
    }


def codex_catalog(request: Data) -> Data:
    tools: set[str] = set()
    skills: list[str] = []
    servers: list[str] = []
    for item in [
        *request.get("input", []),
        {"type": "additional_tools", "tools": request.get("tools", [])},
    ]:
        if item.get("type") == "additional_tools":
            for ns in item["tools"]:
                if ns.get("type") != "namespace":
                    tools.add(ns.get("name", ns["type"]))
                    continue
                for tool in ns["tools"]:
                    tools.add(ns["name"] + "." + tool["name"])
                    tools.update(re.findall(r"^### `([^`\n]+)`", tool.get("description", ""), re.M))
        if item.get("role") != "developer":
            continue
        for block in item.get("content", []):
            text = block.get("text", "")
            if "<skills_instructions>" in text:
                skills.extend(re.findall(r"^- ([\w:-]+): .*\(file:", text, re.M))
                if re.search(r"^- `r\d+` = `[^\n]+`", text) and not skills:
                    raise ValueError("unrecognized skill catalog")
            servers.extend(re.findall(r"^- (mcp__[^:\s]+):", text, re.M))
    return {"tools": sorted(tools), "skills": sorted(skills), "servers": sorted(servers)}


async def mcp_inventory(conf: Data, env: dict[str, str]) -> list[str]:
    params = StdioServerParameters(
        command=conf["command"], args=conf["args"], env={**env, **conf["env"]}
    )
    async with (
        asyncio.timeout(30),
        stdio_client(params) as (reader, writer),
        ClientSession(reader, writer) as session,
    ):
        await session.initialize()
        tools = sorted(t.name for t in (await session.list_tools()).tools)
    if set(tools) - set(CORE):
        raise InvalidRun("inventory", "MCP server advertised extra tools")
    if tools != sorted(CORE):
        raise HearthStartupError("hearth_tools_missing")
    return tools


def assert_catalog(arm: str, actual: Data, init_context: str, *, model: str, expected: str) -> None:
    manifests = json.loads(MANIFEST.read_bytes())
    if model != expected or (arm.startswith("cc_") and model != SONNET):
        raise InvalidRun("model", "agent model differs from its pin")
    pinned = manifests[arm]
    if arm in {"cc_hearth", "cx_hearth"} and actual != pinned:
        # Only missing Hearth tools/servers belong to the product. Other catalog drift is invalid.
        available = {
            **pinned,
            "tools": [
                t
                for t in pinned["tools"]
                if not t.startswith("mcp__hearth__") or t in actual.get("tools", [])
            ],
            "servers": [name for name in pinned["servers"] if name in actual.get("servers", [])],
        }
        if actual.get("disconnected") == ["hearth"]:
            available["disconnected"] = ["hearth"]
        if actual == available:
            raise HearthStartupError(
                "hearth_mcp_disconnected" if actual.get("disconnected") else "hearth_tools_missing"
            )
    if actual != pinned or not actual["tools"]:
        raise InvalidRun("inventory", f"{arm} tool, plugin, skill or server inventory changed")
    if "hearth" not in arm and READER_NAME.search(init_context):
        raise InvalidRun("isolation", "baseline initialization names the reader")
