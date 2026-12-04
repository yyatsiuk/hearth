"""Drive individual MCP handshake frames against a real stdio process."""

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any


class StdioSession:
    def __init__(
        self,
        process: asyncio.subprocess.Process,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.pid = process.pid
        self.reader = reader
        self.writer = writer
        self.next_id = 1

    async def send(self, method: str, **fields: object) -> None:
        message = {"jsonrpc": "2.0", "method": method, **fields}
        self.writer.write(json.dumps(message).encode() + b"\n")
        await self.writer.drain()

    async def receive(self) -> dict[str, Any]:
        line = await asyncio.wait_for(self.reader.readline(), 30)
        assert line, "stdio server exited before replying"
        return json.loads(line)

    async def request(self, method: str, **params: Any) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        await self.send(method, id=request_id, params=params)
        reply = await self.receive()
        assert reply["id"] == request_id and "result" in reply, reply
        return reply["result"]

    async def initialize(self) -> None:
        reply = await self.request(
            "initialize",
            protocolVersion="2025-11-25",
            capabilities={},
            clientInfo={"name": "install-test", "version": "1"},
        )
        assert reply["serverInfo"]["name"] == "hearth"


@asynccontextmanager
async def stdio_server(
    env: dict[str, str], cwd: Path, *, launcher: str | None = None
) -> AsyncIterator[StdioSession]:
    args = ["-c", launcher] if launcher else ["-m", "hearth.mcp.server"]
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-P",
        *args,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    assert process.stdin and process.stdout
    try:
        yield StdioSession(process, process.stdout, process.stdin)
    finally:
        process.stdin.close()
        try:
            assert await asyncio.wait_for(process.wait(), 10) == 0
        except TimeoutError:
            process.kill()
            await process.wait()
            raise
