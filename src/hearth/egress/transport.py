"""HTTPX routing for every hop, with explicit direct and fixed proxy paths."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlsplit

import httpx

from hearth.daemon.transport import GuardedTransport, LeasedStream
from hearth.egress.bridge import ProxyBridge
from hearth.egress.context import record_route
from hearth.egress.dispatch import DISPATCH_HEADER
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute, resolve_route, selected_route_name
from hearth.engine.browser.driver import _finish_cleanup
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_context import current_job


@dataclass(frozen=True)
class ProxyReceipt:
    route: str
    bridge: ProxyBridge
    address: str | None = None

    async def check(self, url: str) -> None:
        await self.bridge.check_stream(url, self.route, self.address)


class ProxyStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, receipt: ProxyReceipt, url: str) -> None:
        self._stream, self._receipt, self._url = stream, receipt, url

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._stream:
                await self._receipt.check(self._url)
                yield chunk
            await self._receipt.check(self._url)
        except httpx.HTTPError as exc:
            await self._receipt.check(self._url)
            raise EgressUnavailable(self._receipt.route) from exc

    async def aclose(self) -> None:
        await self._stream.aclose()


def check_response_peer(gate: Gatekeeper, response: httpx.Response) -> None:
    stream = response.extensions.get("network_stream")
    address = stream.get_extra_info("server_addr") if stream is not None else None
    receipt = response.extensions.get("hearth_proxy")
    if isinstance(receipt, ProxyReceipt):
        receipt.bridge.check_open()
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


_PoolKey = tuple[str, str]


class RoutedTransport(httpx.AsyncBaseTransport):
    def __init__(self, gate: Gatekeeper) -> None:
        self.gate = gate
        self._direct = GuardedTransport(gate)
        self._pools: dict[_PoolKey, tuple[ProxyBridge, httpx.AsyncHTTPTransport]] = {}
        self._users: Counter[ProxyBridge] = Counter()
        self._draining: dict[ProxyBridge, httpx.AsyncHTTPTransport] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._closing: set[asyncio.Event] = set()

    def _close_pool(
        self, bridge: ProxyBridge, transport: httpx.AsyncHTTPTransport | None = None
    ) -> Coroutine[object, object, None]:
        # Register before dropping the lock so shutdown can join an already detached pool.
        done = asyncio.Event()
        self._closing.add(done)

        async def close() -> None:
            try:
                try:
                    if transport is not None:
                        await transport.aclose()
                finally:
                    await bridge.close()
            finally:
                done.set()
                self._closing.discard(done)

        return close()

    def _retire(self, key: _PoolKey) -> tuple[ProxyBridge, httpx.AsyncHTTPTransport] | None:
        bridge, transport = self._pools.pop(key)
        if self._users[bridge]:
            self._draining[bridge] = transport
            return None
        return bridge, transport

    async def _expired(self, key: _PoolKey, bridge: ProxyBridge) -> None:
        async with self._lock:
            pool = self._pools.get(key)
            closing = self._retire(key) if pool and pool[0] is bridge else None
        if closing:
            # Called by the watcher itself; bridge.close() must not join its caller.
            await self._close_pool(*closing)

    async def _release(self, key: _PoolKey, bridge: ProxyBridge) -> None:
        async with self._lock:
            self._users[bridge] -= 1
            if self._users[bridge]:
                return
            del self._users[bridge]
            transport = self._draining.pop(bridge, None)
            pool = self._pools.get(key)
            if pool and pool[0] is bridge and bridge.policy_changed():
                _, transport = self._pools.pop(key)
        if transport is not None:
            await self._close_pool(bridge, transport)

    async def _pool(self, route: ResolvedRoute) -> tuple[ProxyBridge, httpx.AsyncHTTPTransport]:
        key = route.name, current_job.get()
        while True:
            async with AsyncExitStack() as cleanup, self._lock:
                if self._closed:
                    raise RuntimeError("Transport is closed")
                if (
                    isinstance(self.gate, PolicyGate)
                    and self.gate.settings.policy_hash != route.identity
                ):
                    raise EgressUnavailable(route.name)
                if existing := self._pools.get(key):
                    try:
                        existing[0].check(route)
                    except EgressUnavailable:
                        if detached := self._retire(key):
                            cleanup.push_async_callback(
                                _finish_cleanup, self._close_pool(*detached)
                            )
                            continue  # Close outside the lock, then recheck the generation.
                    else:
                        return existing
                bridge = ProxyBridge(
                    self.gate, current_job.get(), on_failure=partial(self._expired, key)
                )
                try:
                    await bridge.start()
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
                    cleanup.push_async_callback(_finish_cleanup, self._close_pool(bridge))
                    raise
                self._pools[key] = bridge, transport
                return bridge, transport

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
        key = route.name, current_job.get()
        self._users[bridge] += 1
        release = partial(self._release, key, bridge)
        try:
            response = await self._send_proxy(request, route, bridge, transport, trace)
        except BaseException:
            await _finish_cleanup(release())
            raise
        if response.is_closed:
            await _finish_cleanup(release())
        else:
            assert isinstance(response.stream, httpx.AsyncByteStream)
            response.stream = LeasedStream(response.stream, release)
        return response

    async def _send_proxy(
        self,
        request: httpx.Request,
        route: ResolvedRoute,
        bridge: ProxyBridge,
        transport: httpx.AsyncHTTPTransport,
        trace: Callable[[str, dict[str, object]], Awaitable[None]] | None,
    ) -> httpx.Response:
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
            stream = response.extensions.get("network_stream")
            local = stream.get_extra_info("client_addr") if stream is not None else None
            address = bridge.pinned_address(local[1]) if local else None
            receipt = ProxyReceipt(route.name, bridge, address)
            await receipt.check(str(request.url))
            response.extensions["hearth_proxy"] = receipt
            check_response_peer(self.gate, response)
            assert isinstance(response.stream, httpx.AsyncByteStream)
            response.stream = ProxyStream(response.stream, receipt, str(request.url))
        except BaseException:
            await response.aclose()
            raise
        return response

    async def aclose(self) -> None:
        self._closed = True
        await _finish_cleanup(self._close())

    async def _close(self) -> None:
        async with AsyncExitStack() as cleanup:
            async with self._lock:
                for done in self._closing:
                    cleanup.push_async_callback(done.wait)
                for bridge, transport in (*self._pools.values(), *self._draining.items()):
                    cleanup.push_async_callback(
                        _finish_cleanup, self._close_pool(bridge, transport)
                    )
                self._pools.clear()
                self._draining.clear()
            await self._direct.aclose()
