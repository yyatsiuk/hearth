"""Chrome native-messaging framing to an existing install-scoped Unix socket."""

import argparse
import asyncio
import contextlib
import json
import logging
import struct
import sys
from pathlib import Path

import httpx
from pydantic import ValidationError

from hearth.connected_browser.protocol import EXTENSION_ID, MAX_WIRE_BYTES, Hello

logger = logging.getLogger(__name__)


async def read_frame(reader: asyncio.StreamReader) -> bytes:
    size = struct.unpack("=I", await reader.readexactly(4))[0]
    if not 0 < size <= MAX_WIRE_BYTES:
        raise ValueError("Invalid native message size")
    return await reader.readexactly(size)


def _write_frame(body: bytes) -> None:
    # Four configured lists of up to 100 canonical origins fit in 128 KiB, below
    # Chrome's 1 MiB limit. Older hosts never request the configured-sites command.
    if len(body) > 128 * 1024:
        raise ValueError("Invalid daemon command size")
    sys.stdout.buffer.write(struct.pack("=I", len(body)) + body)
    sys.stdout.buffer.flush()


async def _incoming(reader: asyncio.StreamReader, client: httpx.AsyncClient) -> None:
    while True:
        body = await read_frame(reader)
        response = await client.post("/v1/browser/event", content=body)
        response.raise_for_status()


async def _outgoing(client: httpx.AsyncClient) -> None:
    while True:
        response = await client.get("/v1/browser/next", headers={"X-Hearth-Site-Suggestions": "1"})
        response.raise_for_status()
        command = response.json()
        if command.get("type") == "disconnect":
            await asyncio.to_thread(_write_frame, response.content)
            return
        if command.get("type") != "idle":
            await asyncio.to_thread(_write_frame, response.content)


async def relay(socket: Path) -> None:
    reader = asyncio.StreamReader(limit=MAX_WIRE_BYTES)
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
    )
    try:
        hello = await read_frame(reader)
        try:
            greeting = Hello.model_validate_json(hello)
        except ValidationError:
            await asyncio.to_thread(_write_frame, json.dumps({"type": "update_required"}).encode())
            raise ValueError("Browser protocol mismatch; update the extension") from None
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket)),
            base_url="http://hearth",
            trust_env=False,
            timeout=125,
        ) as client:
            response = await client.post(
                "/v1/browser/connect", content=hello, headers={"X-Hearth-Resumable": "1"}
            )
            if greeting.resume and response.status_code in {400, 410}:
                await asyncio.to_thread(_write_frame, b'{"type":"disconnect","reason":"ended"}')
                return
            response.raise_for_status()
            client.headers["X-Hearth-Browser"] = response.json()["session"]
            tasks = [
                asyncio.create_task(_incoming(reader, client)),
                asyncio.create_task(_outgoing(client)),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                with contextlib.suppress(httpx.HTTPError):
                    await client.post("/v1/browser/gone", timeout=1)
    finally:
        transport.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Hearth browser native relay")
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("origin")
    args = parser.parse_args()
    if args.origin != f"chrome-extension://{EXTENSION_ID}/" or not args.socket.is_absolute():
        parser.error("Unexpected extension or socket")
    try:
        # Deliberately no Settings/ensure_running: Chrome's GUI environment is not the CLI's.
        asyncio.run(relay(args.socket))
    except (OSError, ValueError, KeyError, httpx.HTTPError, asyncio.IncompleteReadError):
        logger.warning("Hearth native connection ended; start the daemon and reconnect")


if __name__ == "__main__":
    main()
