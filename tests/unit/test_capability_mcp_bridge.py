"""The host bridge serves one stdio MCP server over streamable HTTP on loopback."""

import asyncio
import os
import socket
import subprocess
import sys
import threading
import time

import pytest
from evals.capability.mcp_bridge import (
    MCP_ALIAS,
    StdioSpec,
    container_url,
    relay_plan,
    relay_source,
    serve,
)
from mcp import Client

from tests.support.platform import posix_processes

FAKE = """
import os
from pathlib import Path
from mcp.server.mcpserver import MCPServer

Path(os.environ["CAPBENCH_PID_FILE"]).write_text(str(os.getpid()))
server = MCPServer("fixture", instructions="read the named page")

@server.tool()
def echo(text: str) -> str:
    return "echo:" + text

server.run("stdio")
"""


@posix_processes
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

        async def call() -> tuple[list[str], str, str | None, str | None]:
            async with Client(endpoint.url, mode="legacy") as client:
                listed = await client.list_tools()
                result = await client.call_tool("echo", {"text": "pine"})
                info = client.server_info
                name = info.name if info is not None else None
                return (
                    [tool.name for tool in listed.tools],
                    result.content[0].text,
                    name,
                    client.instructions,
                )

        names, text, server_name, instructions = asyncio.run(call())
        pid = int(pid_file.read_text(encoding="utf-8"))
    assert names == ["echo"]
    assert text == "echo:pine"
    assert server_name == "fixture"
    assert instructions == "read the named page"
    with pytest.raises(OSError):
        os.kill(pid, 0)


def _echo(server: socket.socket, ready: threading.Event) -> None:
    ready.set()
    conn, _ = server.accept()
    with conn:
        while block := conn.recv(65536):
            conn.sendall(block)


def test_relay_copies_bytes_to_a_different_local_port():
    echo = socket.socket()
    echo.bind(("127.0.0.1", 0))
    echo.listen(1)
    target = echo.getsockname()[1]
    ready = threading.Event()
    threading.Thread(target=_echo, args=(echo, ready), daemon=True).start()
    ready.wait(2)
    listen = socket.socket()
    listen.bind(("127.0.0.1", 0))
    port = listen.getsockname()[1]
    listen.close()
    proc = subprocess.Popen(
        [sys.executable, "-c", relay_source(), str(port), "127.0.0.1", str(target)]
    )
    try:
        client = None
        for _ in range(50):
            try:
                client = socket.create_connection(("127.0.0.1", port), timeout=0.2)
                break
            except OSError:
                time.sleep(0.05)
        assert client is not None
        with client:
            client.sendall(b"pine")
            client.settimeout(2)
            assert client.recv(16) == b"pine"
    finally:
        proc.kill()
        proc.wait(timeout=5)
        echo.close()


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
