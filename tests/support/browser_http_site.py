"""Owned streaming fixture for native HTTP cancellation and product reads."""

import asyncio
import gzip
import ssl
import time
from contextlib import asynccontextmanager, suppress

import zstandard

ARTICLE = "Requested engineering example: a bounded queue rejects work when capacity is full.\n"


@asynccontextmanager
async def resource_site(tls: ssl.SSLContext | None = None):
    requests = []
    disconnected = asyncio.Event()
    started = asyncio.Event()

    async def handle(reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            first, *lines = head[:-4].split("\r\n")
            path = first.split()[1]
            headers = {k.lower(): v.strip() for k, v in (line.split(":", 1) for line in lines)}
            requests.append((path, headers, time.monotonic()))
            status, extra, body = 200, "Content-Type: text/plain\r\n", ARTICLE.encode()
            if path == "/file.txt" and headers.get("user-agent", "").startswith("hearth/"):
                status, extra, body = (
                    403,
                    "Content-Type: text/html\r\ncf-mitigated: challenge\r\n",
                    b"Bot check",
                )
            if path.startswith("/large"):
                content = b"x" * 1_000_000
                encoding = path.split("/")[-1]
                body = gzip.compress(content) if encoding == "gzip" else zstandard.compress(content)
                extra += f"Content-Encoding: {encoding}\r\n"
            if path == "/rate.txt":
                status, extra, body = 429, "Retry-After: 0\r\n", b""
            stall = path in {"/rate.txt", "/slow.txt"}
            length = 1000000 if stall else len(body)
            writer.write(
                f"HTTP/1.1 {status} Fixture\r\n{extra}Content-Length: {length}\r\n\r\n".encode()
                + body
            )
            await writer.drain()
            started.set()
            if stall:
                await reader.read()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            disconnected.set()
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()

    async with await asyncio.start_server(handle, "127.0.0.1", 0, ssl=tls) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"{'https' if tls else 'http'}://127.0.0.1:{port}", requests, started, disconnected
