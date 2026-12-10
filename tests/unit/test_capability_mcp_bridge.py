"""The host bridge serves one stdio MCP server over streamable HTTP on loopback."""

import asyncio
import os
import sys

import pytest
from evals.capability.mcp_bridge import MCP_ALIAS, StdioSpec, container_url, relay_plan, serve
from mcp import Client

FAKE = """
import os
from pathlib import Path
from mcp.server.mcpserver import MCPServer

Path(os.environ["CAPBENCH_PID_FILE"]).write_text(str(os.getpid()))
server = MCPServer("fixture")

@server.tool()
def echo(text: str) -> str:
    return "echo:" + text

server.run("stdio")
"""


def test_bridge_forwards_a_tool_call_and_exits_with_the_stdio_server(tmp_path):
    pid_file = tmp_path / "server.pid"
    spec = StdioSpec(
        sys.executable,
        ("-c", FAKE),
        {"CAPBENCH_PID_FILE": str(pid_file)},
    )
    with serve(spec) as endpoint:
        assert endpoint.url == f"http://127.0.0.1:{endpoint.port}/mcp"
        assert endpoint.container_url == container_url(endpoint.port)
        assert endpoint.container_url.startswith(f"http://{MCP_ALIAS}:")

        async def call() -> tuple[list[str], str]:
            async with Client(endpoint.url, mode="legacy") as client:
                listed = await client.list_tools()
                result = await client.call_tool("echo", {"text": "pine"})
            return [tool.name for tool in listed.tools], result.content[0].text

        names, text = asyncio.run(call())
        pid = int(pid_file.read_text())
    assert names == ["echo"]
    assert text == "echo:pine"
    with pytest.raises(OSError):
        os.kill(pid, 0)


def test_relay_joins_the_existing_shell_network_without_a_new_image():
    image = "sha256:" + "ab" * 32
    token = "cd" * 16
    plan = relay_plan(image, token, 44123)
    flat = " ".join(" ".join(step) for step in plan)
    assert f"capbench-shell-{token}" in flat
    assert f"capbench-egress-{token}" in flat
    assert "capbench-mcp" in flat
    assert image in flat
    assert "44123" in flat
    assert "docker pull" not in flat
    assert all(step[0] == "docker" for step in plan)
    assert any(f"capbench-mcp-{token}" in step for step in plan)
