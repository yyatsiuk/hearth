"""Serve one stdio MCP server over streamable HTTP for a container on the shell network.

The shell network is internal, so a container cannot dial the host. The bridge listens on
127.0.0.1. A relay built from the already-pinned image joins the existing egress network
(so it can dial that loopback port via host.docker.internal) and the shell network under
the alias capbench-mcp. Every host-side Claude server uses this alias and port.
"""

import asyncio
import re
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from evals.capability.container_lease import LABEL
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, InputRequiredResult, Tool

MCP_ALIAS = "capbench-mcp"
MCP_PATH = "/mcp"
_HOST = "127.0.0.1"
# One TCP connection at a time is enough for one arm. The relay does not parse HTTP.
_RELAY = """
import socket, sys, threading
port = int(sys.argv[1])
host = sys.argv[2] if len(sys.argv) > 2 else "host.docker.internal"
target = int(sys.argv[3]) if len(sys.argv) > 3 else port
connect_s = float(sys.argv[4]) if len(sys.argv) > 4 else 10.0

def copy(src, dst):
    try:
        while block := src.recv(65536):
            dst.sendall(block)
    except OSError:
        pass
    finally:
        for sock in (src, dst):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

def handle(client):
    try:
        remote = socket.create_connection((host, target), timeout=connect_s)
    except OSError:
        client.close()
        return
    # The timeout bounds the connect only. Left on the socket, it cut every reply slower than
    # 10 s (a rendered page, a long PDF) and the client saw ECONNRESET.
    remote.settimeout(None)
    with client, remote:
        left = threading.Thread(target=copy, args=(client, remote))
        right = threading.Thread(target=copy, args=(remote, client))
        left.start()
        right.start()
        left.join()
        right.join()

listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("0.0.0.0", port))
listener.listen(16)
while True:
    incoming, _ = listener.accept()
    threading.Thread(target=handle, args=(incoming,), daemon=True).start()
"""


@dataclass(frozen=True)
class StdioSpec:
    """One stdio MCP server. env is merged over the SDK's small inherited set."""

    command: str
    args: tuple[str, ...]
    env: dict[str, str]


@dataclass(frozen=True)
class Endpoint:
    port: int
    url: str
    container_url: str


def container_url(port: int) -> str:
    return f"http://{MCP_ALIAS}:{port}{MCP_PATH}"


def _endpoint(port: int) -> Endpoint:
    return Endpoint(port, f"http://{_HOST}:{port}{MCP_PATH}", container_url(port))


class _Proxy(MCPServer[dict[str, object]]):
    """Forward tools/list and tools/call, keeping the stdio server's own name and instructions."""

    def __init__(
        self,
        client: Client,
        *,
        name: str,
        version: str,
        title: str | None,
        instructions: str | None,
    ) -> None:
        self._client: Client | None = client
        super().__init__(
            name,
            title=title,
            instructions=instructions,
            version=version,
            lifespan=self._open,
            log_level="ERROR",
        )

    @asynccontextmanager
    async def _open(self, server: MCPServer[dict[str, object]]) -> AsyncIterator[dict[str, object]]:
        del server
        try:
            yield {}
        finally:
            self._client = None

    def _remote(self) -> Client:
        if self._client is None:
            raise RuntimeError("MCP bridge has no stdio server")
        return self._client

    async def list_tools(self) -> list[Tool]:
        return list((await self._remote().list_tools()).tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: object = None,
    ) -> CallToolResult | InputRequiredResult:
        del context
        return await self._remote().call_tool(name, arguments)


def _security() -> TransportSecuritySettings:
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{_HOST}:*", "localhost:*", "[::1]:*", f"{MCP_ALIAS}:*"],
        allowed_origins=[
            f"http://{_HOST}:*",
            "http://localhost:*",
            "http://[::1]:*",
            f"http://{MCP_ALIAS}:*",
        ],
    )


@dataclass
class _Run:
    ready: threading.Event = field(default_factory=threading.Event)
    stop: threading.Event = field(default_factory=threading.Event)
    endpoint: Endpoint | None = None
    error: BaseException | None = None


async def _until_stopped(stop: threading.Event) -> None:
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()

    def watch() -> None:
        stop.wait()
        loop.call_soon_threadsafe(stopped.set)

    threading.Thread(target=watch, daemon=True).start()
    await stopped.wait()


async def _wait_until_bound(server: uvicorn.Server, task: asyncio.Task[None]) -> int:
    for _ in range(500):
        if server.started or task.done():
            break
        await asyncio.sleep(0.01)
    if task.done() and not server.started:
        await task
    sockets = server.servers[0].sockets if server.started and server.servers else None
    if not sockets:
        raise RuntimeError("MCP bridge did not bind")
    return int(sockets[0].getsockname()[1])


def _proxy(client: Client) -> _Proxy:
    info = client.server_info
    return _Proxy(
        client,
        name=info.name if info is not None and info.name else "capbench-bridge",
        version=info.version if info is not None else "",
        title=getattr(info, "title", None) if info is not None else None,
        instructions=client.instructions,
    )


async def _run(spec: StdioSpec, port: int, run: _Run) -> None:
    params = StdioServerParameters(command=spec.command, args=list(spec.args), env=dict(spec.env))
    client = Client(params)
    await client.__aenter__()
    try:
        await _serve(port, run, _proxy(client))
    finally:
        await client.__aexit__(None, None, None)


async def _serve(port: int, run: _Run, proxy: _Proxy) -> None:
    app = proxy.streamable_http_app(transport_security=_security(), host=_HOST)
    config = uvicorn.Config(
        app, host=_HOST, port=port, log_level="error", access_log=False, proxy_headers=False
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        run.endpoint = _endpoint(await _wait_until_bound(server, task))
        run.ready.set()
        await _until_stopped(run.stop)
        server.should_exit = True
        await task
    finally:
        server.should_exit = True
        if not task.done():
            await task


def _thread_main(spec: StdioSpec, port: int, run: _Run) -> None:
    try:
        asyncio.run(_run(spec, port, run))
    except Exception as exc:
        run.error = exc
        run.ready.set()


@contextmanager
def serve(spec: StdioSpec, port: int = 0) -> Iterator[Endpoint]:
    """One bridge. Leaving the block stops uvicorn and the stdio server it started."""
    run = _Run()
    thread = threading.Thread(target=_thread_main, args=(spec, port, run), daemon=True)
    thread.start()
    if not run.ready.wait(10):
        run.stop.set()
        thread.join(5)
        raise RuntimeError("MCP bridge did not become ready")
    if run.error is not None or run.endpoint is None:
        run.stop.set()
        thread.join(5)
        raise run.error or RuntimeError("MCP bridge did not become ready")
    try:
        yield run.endpoint
    finally:
        run.stop.set()
        thread.join(5)


def relay_source() -> str:
    """The relay program. argv is listen port, then optional target host and target port."""
    return _RELAY


def relay_plan(image: str, token: str, port: int) -> tuple[tuple[str, ...], ...]:
    """Docker arguments that publish the bridge onto the run's existing networks."""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("pin the built Docker image by its immutable image ID")
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("expected a capbench lease token")
    if port not in range(1, 65536):
        raise ValueError("expected a TCP port")
    name = f"{MCP_ALIAS}-{token}"
    create = (
        "docker",
        "create",
        "--name",
        name,
        "--label",
        f"{LABEL}={token}",
        "--network",
        f"capbench-egress-{token}",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--log-driver=none",
        "--entrypoint",
        "python3",
        image,
        "-c",
        _RELAY,
        str(port),
    )
    connect = (
        "docker",
        "network",
        "connect",
        "--alias",
        MCP_ALIAS,
        f"capbench-shell-{token}",
        name,
    )
    return (create, connect, ("docker", "start", name))
