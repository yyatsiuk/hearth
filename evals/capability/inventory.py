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
type Data = dict[str, Any]


def claude_catalog(init: Data) -> Data:
    if any(s.get("status") != "connected" for s in init["mcp_servers"]):
        raise ValueError("disconnected MCP server in agent initialization")
    if any(p.get("path") != "builtin" for p in init["plugins"]):
        raise ValueError("external Claude plugin")
    return {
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
        if tools != sorted(CORE):
            raise ValueError("pinned MCP server did not advertise exactly the five core tools")
        return tools


def assert_catalog(arm: str, actual: Data, init_context: str, *, model: str, expected: str) -> None:
    manifests = json.loads(MANIFEST.read_bytes())
    if actual != manifests[arm] or not actual["tools"]:
        raise InvalidRun("inventory", f"{arm} tool, plugin, skill or server inventory changed")
    if "hearth" not in arm and re.search(r"\bhearth\b|mcp__hearth", init_context, re.I):
        raise InvalidRun("isolation", "baseline initialization names the reader")
    if model != expected or (arm.startswith("cc_") and model != SONNET):
        raise InvalidRun("model", "agent model differs from its pin")
