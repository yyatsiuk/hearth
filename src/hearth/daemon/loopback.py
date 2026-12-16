"""The daemon's address on Windows: a loopback port, and a secret only this user can read.

Python has no Unix sockets on Windows, so file permissions cannot guard the listener and any
local program can reach a port. The daemon therefore writes a private file with its port and
a token made for this run, and refuses every request without that token. A web page cannot
read the file, so it cannot call the daemon either.

The file is the address everywhere else in the code (`paths().socket`): it exists while a
daemon may be there, its identity tells one daemon from the next, and the daemon removes it.
"""

import asyncio
import errno
import logging
import os
import secrets
import socket
import sys
import tempfile
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hearth.config.daemon_paths import paths, uses_loopback
from hearth.system.files import open_nofollow, patiently, replace

log = logging.getLogger(__name__)

# Names one start in the child's environment and in the file it then publishes.
START_ID = "HEARTH_START_ID"
_MAX_FILE = 4096
_HOST = "127.0.0.1"
_MARK_S = 0.5  # a stop waits this long for a virus scanner to let go of the file


def _refusal() -> OSError:
    return ConnectionRefusedError(errno.ECONNREFUSED, os.strerror(errno.ECONNREFUSED))


class Endpoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    port: int = Field(ge=1, le=65535)
    token: str = Field(min_length=32, repr=False)
    start: str
    closing: bool = False


def read(address: Path) -> Endpoint | None:
    """The published endpoint, or None when the file is missing, partial or not ours."""
    try:
        descriptor = patiently(lambda: open_nofollow(address, os.O_RDONLY, wait=False))
        with os.fdopen(descriptor, "rb") as stream:
            return Endpoint.model_validate_json(stream.read(_MAX_FILE))
    except (FileNotFoundError, NotADirectoryError, ValidationError):
        return None
    except OSError as exc:  # held by another program, or a link in its place
        log.warning("Cannot read the daemon's address file (%s)", type(exc).__name__)
        return None


def _live(address: Path) -> Endpoint | None:
    # A crashed daemon leaves its file behind, and its port can belong to another program
    # by now. The lock that lives as long as the daemon decides, before anything is sent.
    endpoint = read(address)
    if endpoint is None or endpoint.closing or not paths().owner_active():
        return None
    return endpoint


def listen() -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # Without it another program may bind the same port and receive our clients.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((_HOST, 0))
        listener.listen(128)
    except BaseException:
        listener.close()
        raise
    return listener


def publish(address: Path, listener: socket.socket, start: str) -> Endpoint:
    """Write the address file in one step, so a client reads all of it or none."""
    endpoint = Endpoint(
        port=listener.getsockname()[1],
        token=secrets.token_urlsafe(32),
        start=start,
    )
    descriptor, temporary = tempfile.mkstemp(dir=address.parent, prefix=".endpoint-")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(endpoint.model_dump_json().encode())
        replace(temporary, address)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return endpoint


def close(address: Path, endpoint: Endpoint) -> None:
    """Send clients away before the listener closes; the file keeps its identity."""
    if read(address) != endpoint:
        return  # Another daemon's file, or already closing.
    closing = endpoint.model_copy(update={"closing": True}).model_dump_json().encode()
    try:
        descriptor = patiently(
            lambda: open_nofollow(address, os.O_WRONLY | os.O_TRUNC), held_s=_MARK_S
        )
    except PermissionError:
        if sys.platform != "win32":
            raise
        # Clients then learn it from the refused connection.
        log.warning("Could not mark the address file closing")
        return
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(closing)


def transport(address: Path) -> httpx.AsyncBaseTransport:
    """How a client reaches the daemon at `address`, on every system."""
    if uses_loopback():
        return Transport(address)
    return httpx.AsyncHTTPTransport(uds=str(address), verify=False)


class Transport(httpx.AsyncBaseTransport):
    """Finds the daemon for each request: a client outlives many daemons and their ports."""

    def __init__(self, address: Path) -> None:
        self._address = address
        self._http = httpx.AsyncHTTPTransport(verify=False)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        endpoint = await asyncio.to_thread(_live, self._address)
        if endpoint is None:
            raise httpx.ConnectError("No daemon is listening", request=request) from _refusal()
        headers = httpx.Headers(request.headers)
        headers["Authorization"] = f"Bearer {endpoint.token}"
        outgoing = httpx.Request(
            request.method,
            request.url.copy_with(host=_HOST, port=endpoint.port),
            headers=headers,
            stream=request.stream,
            extensions=request.extensions,
        )
        try:
            return await self._http.handle_async_request(outgoing)
        except httpx.ConnectTimeout:
            # Windows retries a refused loopback connection for about two seconds.
            raise httpx.ConnectError("No daemon is listening", request=request) from _refusal()

    async def aclose(self) -> None:
        await self._http.aclose()
