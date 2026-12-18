"""Connect only to admitted addresses, preserving the original Host and TLS identity."""

import asyncio
import ipaddress
import ssl
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from functools import partial

import httpx

from hearth.cleanup import finish_cleanup
from hearth.egress.good_addresses import GoodAddresses
from hearth.policy.gate import Resolver, resolve_host
from hearth.ports import Gatekeeper

# Each daemon client keeps a small working set across origins, plus live responses.
_MAX_IDLE_ORIGINS = 16
# Connect limit of every attempt that has another address behind it. RFC 8305 puts the
# fallback to the next address at 250 ms to 2 s; without a limit a family that drops packets
# cost the OS connect timeout (about 75 s on macOS) and, under the default 30 s read budget,
# the read ended with a ConnectTimeout before the other family was tried.
_ATTEMPT_CONNECT_S = 2.0
_Origin = tuple[str, str, int | None]


@dataclass
class _OriginPool:
    transport: httpx.AsyncHTTPTransport
    users: int = 0


class LeasedStream(httpx.AsyncByteStream):
    def __init__(
        self, stream: httpx.AsyncByteStream, release: Callable[[], Awaitable[None]]
    ) -> None:
        self._stream, self._release = stream, release
        self._closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await finish_cleanup(self._close())

    async def _close(self) -> None:
        try:
            await self._stream.aclose()
        finally:
            await self._release()


def _short_attempt(extensions: dict[str, object]) -> dict[str, object]:
    """The request's extensions with a connect limit of at most `_ATTEMPT_CONNECT_S`."""
    timeout = extensions.get("timeout")
    limits = dict(timeout) if isinstance(timeout, dict) else {}
    connect = limits.get("connect")
    limits["connect"] = (
        _ATTEMPT_CONNECT_S if connect is None else min(float(connect), _ATTEMPT_CONNECT_S)
    )
    return {**extensions, "timeout": limits}


class GuardedTransport(httpx.AsyncBaseTransport):
    def __init__(self, gate: Gatekeeper, *, resolver: Resolver = resolve_host) -> None:
        self._gate, self._resolver = gate, resolver
        # Different names sharing an IP must never reuse a TLS session verified for another name.
        self._pools: dict[_Origin, _OriginPool] = {}
        self._idle: OrderedDict[_Origin, None] = OrderedDict()
        self._ssl: ssl.SSLContext | None = None
        self._closed = False
        self._good = GoodAddresses()

    def _acquire(self, origin: _Origin) -> _OriginPool:
        if self._closed:
            raise RuntimeError("Transport is closed")
        if origin not in self._pools:
            if self._ssl is None:
                self._ssl = httpx.create_ssl_context(trust_env=False)
            transport = httpx.AsyncHTTPTransport(verify=self._ssl, trust_env=False)
            self._pools[origin] = _OriginPool(transport)
        pool = self._pools[origin]
        pool.users += 1
        self._idle.pop(origin, None)
        return pool

    async def _release(self, origin: _Origin, pool: _OriginPool) -> None:
        pool.users -= 1
        if pool.users or self._closed:
            return
        self._idle[origin] = None
        if len(self._idle) > _MAX_IDLE_ORIGINS:
            oldest, _ = self._idle.popitem(last=False)
            await finish_cleanup(self._pools.pop(oldest).transport.aclose())

    async def _addresses(self, request: httpx.Request) -> tuple[str, ...]:
        host = request.url.host
        try:
            ipaddress.ip_address(host)
            addresses: tuple[str, ...] = (host,)
        except ValueError:
            try:
                async with asyncio.timeout(5):
                    addresses = await self._resolver(host)
            except (TimeoutError, OSError) as exc:
                raise httpx.ConnectError("DNS resolution failed", request=request) from exc
        if not addresses:
            raise httpx.ConnectError("DNS returned no addresses", request=request)
        for address in addresses:
            target = request.url.copy_with(host=address)
            if not (await self._gate.allows(str(target))).allowed:
                raise httpx.ConnectError(
                    "Resolved connection address refused by policy", request=request
                )
        return addresses

    async def handle_async_request(
        self, request: httpx.Request, *, before_send: Callable[[], Awaitable[None]] | None = None
    ) -> httpx.Response:
        addresses = await self._addresses(request)
        caller_trace = request.extensions.get("trace")

        async def trace(event: str, info: dict[str, object]) -> None:
            if caller_trace is not None:
                await caller_trace(event, info)
            if before_send is not None and event in {
                "http11.send_request_headers.started",
                "http2.send_request_headers.started",
            }:
                # Connection setup and caller authorization can both outlive the initial route.
                await before_send()

        extensions = {**request.extensions, "sni_hostname": request.url.host}
        if before_send is not None:
            extensions["trace"] = trace
        origin = (request.url.scheme, request.url.host, request.url.port)
        pool = self._acquire(origin)
        try:
            response = await self._send(pool.transport, request, addresses, extensions, before_send)
        except BaseException:
            await self._release(origin, pool)
            raise
        if response.is_closed:
            await self._release(origin, pool)
        else:
            assert isinstance(response.stream, httpx.AsyncByteStream)
            response.stream = LeasedStream(response.stream, partial(self._release, origin, pool))
        return response

    async def _send(
        self,
        transport: httpx.AsyncHTTPTransport,
        request: httpx.Request,
        addresses: tuple[str, ...],
        extensions: dict[str, object],
        before_send: Callable[[], Awaitable[None]] | None,
    ) -> httpx.Response:
        """Try the host's addresses in order; the one that connects is tried first next time."""
        host = request.url.host
        ordered = self._good.order(host, addresses)
        for index, address in enumerate(ordered):
            last = index == len(ordered) - 1
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions=extensions if last else _short_attempt(extensions),
            )
            if before_send is not None:
                await before_send()
            try:
                response = await transport.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                self._good.failed(host, address)
                if last:
                    raise
                continue
            if len(ordered) > 1:
                self._good.worked(host, address)
            return response
        raise AssertionError("Non-empty address list exhausted without response or error")

    async def aclose(self) -> None:
        self._closed = True
        cleanup = AsyncExitStack()
        for pool in self._pools.values():
            cleanup.push_async_callback(pool.transport.aclose)
        self._pools.clear()
        self._idle.clear()
        await finish_cleanup(cleanup.aclose())
