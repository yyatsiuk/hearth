"""Connect only to admitted addresses, preserving the original Host and TLS identity."""

import asyncio
import ipaddress
from collections.abc import Awaitable, Callable

import httpx

from hearth.policy import Resolver, resolve_host
from hearth.ports import Gatekeeper


class GuardedTransport(httpx.AsyncBaseTransport):
    def __init__(self, gate: Gatekeeper, *, resolver: Resolver = resolve_host) -> None:
        self._gate, self._resolver = gate, resolver
        # Different names sharing an IP must never reuse a TLS session verified for another name.
        self._pools: dict[tuple[str, str, int | None], httpx.AsyncHTTPTransport] = {}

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
        if origin not in self._pools:
            self._pools[origin] = httpx.AsyncHTTPTransport(trust_env=False)
        for index, address in enumerate(addresses):
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions=extensions,
            )
            if before_send is not None:
                await before_send()
            try:
                return await self._pools[origin].handle_async_request(pinned)
            except httpx.ConnectError:
                if index == len(addresses) - 1:
                    raise
        raise AssertionError("Non-empty address list exhausted without response or error")

    async def aclose(self) -> None:
        await asyncio.gather(*(pool.aclose() for pool in self._pools.values()))
