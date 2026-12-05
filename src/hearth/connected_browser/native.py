"""Chrome native-messaging framing to an existing install-scoped Unix socket."""

import argparse
import asyncio
import contextlib
import errno
import json
import logging
import struct
import sys
from pathlib import Path

import httpx
from pydantic import TypeAdapter, ValidationError

from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.connected_browser import presence
from hearth.connected_browser.protocol import (
    EXTENSION_ID,
    MAX_WIRE_BYTES,
    Hello,
    KeepaliveProbe,
    Pause,
    StartupProbe,
)

logger = logging.getLogger(__name__)
_GREETING = TypeAdapter(Hello | StartupProbe | KeepaliveProbe | Pause)


async def read_frame(reader: asyncio.StreamReader) -> bytes:
    size = struct.unpack("=I", await reader.readexactly(4))[0]
    if not 0 < size <= MAX_WIRE_BYTES:
        raise ValueError("Invalid native message size")
    return await reader.readexactly(size)


def _write_frame(body: bytes) -> None:
    # A read can carry two lists of 500 hostnames of up to 253 bytes, plus the
    # shipped domains. Keep the frame bounded below Chrome's 1 MiB native limit.
    if len(body) > 384 * 1024:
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


async def _wait_for_socket(reader: asyncio.StreamReader, socket: Path) -> bool:
    # One native process waits for Hearth use. Closing the Chrome port cancels it.
    if await asyncio.to_thread(socket.is_socket):
        return True
    await asyncio.to_thread(_write_frame, b'{"type":"startup_waiting"}')
    closed = asyncio.create_task(reader.read(1))
    delay = 0.5
    try:
        while not await asyncio.to_thread(socket.is_socket):
            done, _ = await asyncio.wait({closed}, timeout=delay)
            if done:
                return False
            delay = min(delay * 2, 15)
        return True
    finally:
        closed.cancel()
        await asyncio.gather(closed, return_exceptions=True)


async def _startup(reader: asyncio.StreamReader, socket: Path, profile: bool) -> None:
    settings = Settings()
    if settings.connected_any_site.enabled or settings.connected_startup.enabled or profile:
        if not await _wait_for_socket(reader, socket):
            return
        settings = Settings()
    reply = {
        "type": "startup_ready",
        "enabled": settings.connected_any_site.enabled or settings.connected_startup.enabled,
        "keepalive": settings.connected_any_site.enabled or settings.connected_keepalive.enabled,
    }
    await asyncio.to_thread(_write_frame, json.dumps(reply).encode())


def _no_listener(error: httpx.ConnectError) -> bool:
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, OSError) and cause.errno in {errno.ENOENT, errno.ECONNREFUSED}:
            return True
        cause = cause.__cause__ or cause.__context__
    return False


async def _connect_kept(
    reader: asyncio.StreamReader, client: httpx.AsyncClient, hello: bytes, headers: dict[str, str]
) -> httpx.Response | None:
    # A stopped daemon can leave a socket node behind. Wait in this one host for an
    # actual listener, so Chrome never has to launch a new process for each retry.
    closed = asyncio.create_task(reader.read(1))
    delay = 0.5
    try:
        while not closed.done():
            try:
                return await client.post("/v1/browser/keepalive", content=hello, headers=headers)
            except httpx.ConnectError as exc:
                if not _no_listener(exc):
                    raise
            await asyncio.wait({closed}, timeout=delay)
            delay = min(delay * 2, 5)
        return None
    finally:
        closed.cancel()
        await asyncio.gather(closed, return_exceptions=True)


async def relay(socket: Path) -> None:
    reader = asyncio.StreamReader(limit=MAX_WIRE_BYTES)
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
    )
    try:
        hello = await read_frame(reader)
        # A one-shot settings query opens no daemon session, even when Chrome starts
        # before Hearth. The launcher binds HEARTH_HOME to the install that staged it.
        try:
            greeting = _GREETING.validate_json(hello)
        except ValidationError:
            await asyncio.to_thread(_write_frame, b'{"type":"update_required"}')
            raise ValueError("Browser protocol mismatch; update the extension") from None
        if isinstance(greeting, StartupProbe):
            await _startup(reader, socket, greeting.profile)
            return
        if isinstance(greeting, Pause):
            await asyncio.to_thread(presence.record, "paused")
            await asyncio.to_thread(_write_frame, b'{"type":"paused"}')
            return
        route = "/v1/browser/connect"
        headers = {"X-Hearth-Resumable": "1"}
        if isinstance(greeting, KeepaliveProbe):
            settings = Settings()
            if not settings.keepalive_for(greeting.profile):
                await asyncio.to_thread(
                    presence.record, "ready" if greeting.profile else "install_startup"
                )
                await asyncio.to_thread(
                    _write_frame, b'{"type":"disconnect","reason":"keepalive_off"}'
                )
                return
            # An old daemon answers 404. Never upgrade this into an ordinary Connect.
            route = "/v1/browser/keepalive"
            headers["X-Hearth-Profile-Startup"] = "1" if greeting.profile else "0"
            greeting = greeting.hello
            hello = greeting.model_dump_json(exclude_none=True).encode()
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket)),
            base_url="http://hearth",
            trust_env=False,
            timeout=125,
        ) as client:
            response = (
                await _connect_kept(reader, client, hello, headers)
                if route.endswith("/keepalive")
                else await client.post(route, content=hello, headers=headers)
            )
            if response is None:
                return
            if route.endswith("/keepalive") and response.status_code in {403, 404, 410}:
                reason = "owner" if response.status_code == 410 else "keepalive_off"
                await asyncio.to_thread(
                    _write_frame, json.dumps({"type": "disconnect", "reason": reason}).encode()
                )
                return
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
        # Chrome never starts a daemon. Normal connections use only the bound socket.
        layout = paths()
        # Launchers staged before home-scoped IPC still pass their installation address.
        address = layout.socket if args.socket == layout.install_socket else args.socket
        asyncio.run(relay(address))
    except (OSError, ValueError, KeyError, httpx.HTTPError, asyncio.IncompleteReadError):
        logger.warning("Hearth native connection ended; start the daemon and reconnect")


if __name__ == "__main__":
    main()
