"""Pinned direct sockets and authenticated fixed-proxy tunnels; no origin TLS interception."""

import asyncio
import base64
import ipaddress
import ssl
from contextlib import suppress
from typing import Literal
from urllib.parse import urlsplit

from hearth.egress.bridge_http import MAX_HEADERS, read_head
from hearth.egress.errors import EgressUnavailable, origin_refusal
from hearth.egress.selection import ResolvedRoute
from hearth.ports import Gatekeeper

IDLE_S = 60


async def open_tunnel(
    route: ResolvedRoute, target_ip: str, target_port: int, gate: Gatekeeper
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    phase = "connect"
    writer: asyncio.StreamWriter | None = None
    try:
        async with asyncio.timeout(10):
            reader, writer = await _connect(route, target_ip, target_port)
            phase = "peer_check"
            peer = writer.get_extra_info("peername")
            address = str(ipaddress.ip_address(peer[0])) if peer else ""
            if route.proxy is None:
                if address != str(ipaddress.ip_address(target_ip)) or not gate.address_allowed(
                    address
                ):
                    raise ValueError("Connected target refused")
            else:
                if address not in route.proxy_addresses:
                    raise ValueError("Connected proxy differs from configured endpoint")
                if urlsplit(route.proxy).scheme == "socks5":
                    phase = "socks_handshake"
                    await _socks(reader, writer, route, target_ip, target_port)
                else:
                    phase = "http_connect"
                    await _http(reader, writer, route, target_ip, target_port)
            return reader, writer
    except (
        OSError,
        ValueError,
        TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ) as exc:
        if writer:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
        if route.proxy is None and phase == "connect" and (refusal := origin_refusal(exc)):
            raise refusal from exc
        failure = EgressUnavailable(route.name)
        failure.diagnostics.update(tunnel_phase=phase, cause=type(exc).__name__)
        raise failure from exc
    except BaseException:
        if writer:
            writer.close()
        raise


async def _connect(
    route: ResolvedRoute, target_ip: str, target_port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    if route.proxy is None:
        return await asyncio.open_connection(target_ip, target_port, limit=MAX_HEADERS)
    parsed = urlsplit(route.proxy)
    if not route.proxy_addresses or parsed.hostname is None:
        raise ValueError("Proxy endpoint has no admitted addresses")
    secure = parsed.scheme == "https"
    return await asyncio.open_connection(
        route.proxy_addresses[0],
        parsed.port or {"http": 80, "https": 443, "socks5": 1080}[parsed.scheme],
        ssl=ssl.create_default_context() if secure else None,
        server_hostname=parsed.hostname if secure else None,
        limit=MAX_HEADERS,
    )


def _credentials(route: ResolvedRoute) -> tuple[bytes, bytes] | None:
    if route.credentials is None:
        return None
    username = route.credentials.username.get_secret_value().encode()
    password = route.credentials.password.get_secret_value().encode()
    if not 0 < len(username) <= 255 or not 0 < len(password) <= 255 or b":" in username:
        raise ValueError("Invalid proxy credentials")
    return username, password


async def _http(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    route: ResolvedRoute,
    target_ip: str,
    target_port: int,
) -> None:
    authority = f"[{target_ip}]:{target_port}" if ":" in target_ip else f"{target_ip}:{target_port}"
    credentials = _credentials(route)
    auth = ""
    if credentials:
        encoded = base64.b64encode(b":".join(credentials)).decode()
        auth = f"Proxy-Authorization: Basic {encoded}\r\n"
    writer.write(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n{auth}\r\n".encode())
    await writer.drain()
    head = await read_head(reader)
    line = head.split(b"\r\n", 1)[0].split(b" ")
    if len(line) < 2 or line[0] not in {b"HTTP/1.0", b"HTTP/1.1"} or line[1] != b"200":
        raise ValueError("Proxy CONNECT refused")


async def _socks(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    route: ResolvedRoute,
    target_ip: str,
    target_port: int,
) -> None:
    credentials = _credentials(route)
    method = 2 if credentials else 0
    writer.write(bytes((5, 1, method)))
    await writer.drain()
    if await reader.readexactly(2) != bytes((5, method)):
        raise ValueError("Proxy SOCKS authentication method refused")
    if credentials:
        username, password = credentials
        writer.write(bytes((1, len(username))) + username + bytes((len(password),)) + password)
        await writer.drain()
        if await reader.readexactly(2) != b"\x01\x00":
            raise ValueError("Proxy SOCKS authentication refused")
    address = ipaddress.ip_address(target_ip)
    writer.write(
        bytes((5, 1, 0, 1 if address.version == 4 else 4))
        + address.packed
        + target_port.to_bytes(2, "big")
    )
    await writer.drain()
    version, status, reserved, kind = await reader.readexactly(4)
    if (version, status, reserved) != (5, 0, 0) or kind not in {1, 3, 4}:
        raise ValueError("Proxy SOCKS connection refused")
    length = (await reader.readexactly(1))[0] if kind == 3 else 4 if kind == 1 else 16
    await reader.readexactly(length + 2)


class DownstreamClosed(ConnectionError):
    """The requesting client disconnected; the configured route is still usable."""


def idle_timeout() -> asyncio.Timeout:
    """One idle limit for a whole connection; every `relay` on it moves the deadline."""
    return asyncio.timeout(IDLE_S)


def _carried(idle: asyncio.Timeout) -> None:
    # A limit that has fired is already cancelling this relay and cannot be moved.
    if not idle.expired():
        idle.reschedule(asyncio.get_running_loop().time() + IDLE_S)


async def relay(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    downstream: Literal["reader", "writer"],
    idle: asyncio.Timeout,
) -> None:
    """Copy one direction, counting each chunk as activity on the shared idle limit."""
    while True:
        try:
            data = await reader.read(65536)
        except OSError as exc:
            if downstream == "reader":
                raise DownstreamClosed from exc
            raise
        if not data:
            break
        _carried(idle)
        try:
            writer.write(data)
            await writer.drain()
        except OSError as exc:
            if downstream == "writer":
                raise DownstreamClosed from exc
            raise
        _carried(idle)
    try:
        if writer.can_write_eof():
            writer.write_eof()
        else:
            writer.close()
    except OSError as exc:
        if downstream == "writer":
            raise DownstreamClosed from exc
        raise
