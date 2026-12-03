"""HTTPX routing for every hop, with explicit direct and fixed proxy paths."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlsplit

import httpx

from hearth.daemon.transport import GuardedTransport
from hearth.egress.bridge import ProxyBridge
from hearth.egress.context import record_route
from hearth.egress.dispatch import DISPATCH_HEADER
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute, resolve_route, selected_route_name
from hearth.engine.browser import _finish_cleanup
from hearth.policy import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_context import current_job


@dataclass(frozen=True)
class ProxyReceipt:
    route: str
    bridge: ProxyBridge


class ProxyStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, receipt: ProxyReceipt) -> None:
        self._stream, self._receipt = stream, receipt

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._stream:
                self._receipt.bridge.check()
                yield chunk
            self._receipt.bridge.check()
        except httpx.HTTPError as exc:
            self._receipt.bridge.check()
            raise EgressUnavailable(self._receipt.route) from exc

    async def aclose(self) -> None:
        await self._stream.aclose()


def check_response_peer(gate: Gatekeeper, response: httpx.Response) -> None:
    stream = response.extensions.get("network_stream")
    address = stream.get_extra_info("server_addr") if stream is not None else None
    receipt = response.extensions.get("hearth_proxy")
    if isinstance(receipt, ProxyReceipt):
        receipt.bridge.check()
        proxy = urlsplit(receipt.bridge.proxy["server"])
        if not address or str(address[0]) != proxy.hostname or address[1] != proxy.port:
            raise EgressUnavailable(receipt.route)
        return
    # Keep the direct connected-peer check unchanged, including refusal of missing metadata.
    if not gate.address_allowed(str(address[0]) if address else "::"):
        raise PermissionError("private_address: connected server address is not allowed")


def _proxy_request(request: httpx.Request, token: str | None = None) -> httpx.Request:
    extensions = dict(request.extensions)
    headers = httpx.Headers(request.headers)
    if token is not None:
        headers[DISPATCH_HEADER] = token
    trace: Callable[[str, dict[str, object]], Awaitable[None]] | None = extensions.get("trace")
    if trace is not None:

        async def through_proxy(event: str, info: dict[str, object]) -> None:
            # A local handoff precedes upstream setup; an origin response is the safe pacing ack.
            if event in {
                "http11.send_request_headers.complete",
                "http2.send_request_headers.complete",
            }:
                return
            if event in {
                "http11.send_request_headers.started",
                "http2.send_request_headers.started",
            } and (token is not None or getattr(info.get("request"), "method", None) == b"CONNECT"):
                return
            await trace(event, info)

        extensions["trace"] = through_proxy
    return httpx.Request(
        request.method,
        request.url,
        headers=headers,
        stream=request.stream,
        extensions=extensions,
    )


_PoolKey = tuple[str, str, str]


class RoutedTransport(httpx.AsyncBaseTransport):
    def __init__(self, gate: Gatekeeper) -> None:
        self.gate = gate
        self._direct = GuardedTransport(gate)
        self._pools: dict[_PoolKey, tuple[ProxyBridge, httpx.AsyncHTTPTransport]] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    async def _discard(self, key: _PoolKey) -> None:
        bridge, transport = self._pools.pop(key)
        try:
            await transport.aclose()
        finally:
            await bridge.close()

    async def _expired(self, key: _PoolKey, bridge: ProxyBridge) -> None:
        async with self._lock:
            pool = self._pools.get(key)
            if pool and pool[0] is bridge:
                await self._discard(key)

    async def _pool(self, route: ResolvedRoute) -> tuple[ProxyBridge, httpx.AsyncHTTPTransport]:
        key = route.name, route.identity, current_job.get()
        async with self._lock:
            if self._closed:
                raise RuntimeError("Transport is closed")
            if (
                isinstance(self.gate, PolicyGate)
                and self.gate.settings.policy_hash != route.identity
            ):
                raise EgressUnavailable(route.name)
            for previous in tuple(self._pools):
                if previous[1] != route.identity:
                    # A policy change revokes even the old generation's active tunnels.
                    await _finish_cleanup(self._discard(previous))
            if key in self._pools:
                bridge, _ = self._pools[key]
                try:
                    bridge.check()
                except EgressUnavailable:
                    # A failed relay is terminal; the next operation needs a fresh same-route pool.
                    await _finish_cleanup(self._discard(key))
            if key not in self._pools:
                bridge = await ProxyBridge(
                    self.gate, current_job.get(), on_failure=partial(self._expired, key)
                ).start()
                try:
                    # Startup refreshes policy and yields while binding the listener.
                    bridge.check(route)
                    proxy = bridge.proxy
                    transport = httpx.AsyncHTTPTransport(
                        proxy=httpx.Proxy(
                            proxy["server"], auth=(proxy["username"], proxy["password"])
                        ),
                        trust_env=False,
                        retries=0,
                        http2=True,
                    )
                except BaseException:
                    await _finish_cleanup(bridge.close())
                    raise
                self._pools[key] = bridge, transport
            return self._pools[key]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        trace: Callable[[str, dict[str, object]], Awaitable[None]] | None = request.extensions.get(
            "trace"
        )
        if trace is not None:
            await trace("hearth.transport.prepare", {})
        route = await resolve_route(self.gate, str(request.url))
        record_route(route.name)
        if route.name == "direct":

            async def still_direct() -> None:
                name = await selected_route_name(self.gate, str(request.url))
                identity = (
                    self.gate.settings.policy_hash
                    if isinstance(self.gate, PolicyGate)
                    else "direct"
                )
                if name != route.name or identity != route.identity:
                    raise EgressUnavailable(name)

            return await self._direct.handle_async_request(request, before_send=still_direct)
        bridge, transport = await self._pool(route)
        await bridge.validate(str(request.url))

        async def origin_start() -> None:
            assert trace is not None
            await trace("http11.send_request_headers.started", {})

        manager = (
            bridge.dispatch(str(request.url), origin_start)
            if trace is not None and request.url.scheme == "http"
            else nullcontext(None)
        )
        with manager as dispatch:
            try:
                response = await transport.handle_async_request(
                    _proxy_request(request, dispatch[0] if dispatch else None)
                )
            except httpx.HTTPError as exc:
                if dispatch:
                    dispatch[1].check()
                bridge.check()
                raise EgressUnavailable(route.name) from exc
            if dispatch:
                try:
                    dispatch[1].check()
                except BaseException:
                    await response.aclose()
                    raise
        try:
            bridge.check()
            receipt = ProxyReceipt(route.name, bridge)
            response.extensions["hearth_proxy"] = receipt
            check_response_peer(self.gate, response)
            assert isinstance(response.stream, httpx.AsyncByteStream)
            response.stream = ProxyStream(response.stream, receipt)
        except BaseException:
            await response.aclose()
            raise
        return response

    async def aclose(self) -> None:
        self._closed = True
        await _finish_cleanup(self._close())

    async def _close(self) -> None:
        async with self._lock, AsyncExitStack() as cleanup:
            for key in self._pools:
                cleanup.push_async_callback(self._discard, key)
            await self._direct.aclose()
