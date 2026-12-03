"""HTTP bodies and proxy policy generations have separate lifetimes."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.daemon.transport import GuardedTransport
from hearth.egress.bridge import ProxyBridge
from hearth.egress.bridge_http import ProxyRequest
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute
from hearth.egress.transport import RoutedTransport
from hearth.policy.gate import PolicyGate


async def test_idle_origins_are_bounded_without_interrupting_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.daemon.transport._MAX_IDLE_ORIGINS", 2, raising=False)
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    opened: list[httpx.AsyncHTTPTransport] = []
    closed: list[httpx.AsyncHTTPTransport] = []

    async def handle(pool: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        opened.append(pool)
        return httpx.Response(200, stream=httpx.ByteStream(b"fixture"))

    async def close(pool: httpx.AsyncHTTPTransport) -> None:
        closed.append(pool)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "aclose", close)
    async with (
        httpx.AsyncClient(transport=GuardedTransport(gate)) as client,
        client.stream("GET", "http://127.0.0.1:8000/") as held,
    ):
        for port in (8001, 8002, 8001, 8003):
            assert (await client.get(f"http://127.0.0.1:{port}/")).content == b"fixture"
        assert opened[1] is opened[3]
        assert closed == [opened[2]]
        assert await held.aread() == b"fixture"
    assert set(closed) == set(opened) and len(closed) == len(set(closed))


async def test_superseded_proxy_listener_closes_on_replacement() -> None:
    gate = PolicyGate(Settings())
    async with RoutedTransport(gate) as routed:
        old, _ = await routed._pool(ResolvedRoute("fixed", identity=gate.settings.policy_hash))
        gate.settings = gate.settings.model_copy(
            update={"policy_defaults": PolicySettings(default_min_interval_s=1.25)}
        )
        current, _ = await routed._pool(ResolvedRoute("fixed", identity=gate.settings.policy_hash))
        assert old._server is not None and not old._server.is_serving()
        assert current._server is not None and current._server.is_serving()


async def test_unused_proxy_listener_closes_when_policy_changes() -> None:
    gate = PolicyGate(Settings())
    async with RoutedTransport(gate) as routed:
        old, _ = await routed._pool(ResolvedRoute("fixed", identity=gate.settings.policy_hash))
        gate.settings = gate.settings.model_copy(
            update={"policy_defaults": PolicySettings(default_min_interval_s=1.25)}
        )
        assert old._watcher is not None
        await asyncio.wait_for(asyncio.shield(old._watcher), timeout=3)
        assert old._server is not None and not old._server.is_serving()
        assert not routed._pools


async def test_forwarding_receipts_keep_only_recent_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.egress.bridge._MAX_FORWARDED", 2, raising=False)
    monkeypatch.setattr("hearth.egress.bridge.relay", AsyncMock())
    bridge = ProxyBridge(PolicyGate(Settings()))
    reader = asyncio.StreamReader()
    writer = MagicMock(spec=asyncio.StreamWriter)
    urls = [f"http://example.com/page/{i}" for i in range(3)]
    for url in (urls[0], urls[1], urls[0], urls[2]):
        await bridge._forward(ProxyRequest("GET", url, (), 0), b"", reader, writer, reader, writer)
    assert bridge.was_forwarded(urls[0]) and bridge.was_forwarded(urls[2])
    assert not bridge.was_forwarded(urls[1])


async def test_proxy_pool_rejects_a_generation_change_during_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = PolicyGate(Settings())
    route = ResolvedRoute("fixed", identity=gate.settings.policy_hash)
    started: list[ProxyBridge] = []
    original_start = ProxyBridge.start

    async def start(bridge: ProxyBridge) -> ProxyBridge:
        gate.settings = gate.settings.model_copy(
            update={"policy_defaults": PolicySettings(default_min_interval_s=1.25)}
        )
        started.append(await original_start(bridge))
        return bridge

    monkeypatch.setattr(ProxyBridge, "start", start)
    async with RoutedTransport(gate) as routed:
        with pytest.raises(EgressUnavailable):
            await routed._pool(route)
        assert not routed._pools
        assert started[0]._server is not None and not started[0]._server.is_serving()


async def test_cancelling_stream_close_finishes_the_underlying_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closing, resume, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Body(httpx.ByteStream):
        async def aclose(self) -> None:
            closing.set()
            await resume.wait()
            closed.set()

    async def handle(pool: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Body(b"fixture"))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    async with GuardedTransport(gate) as transport:
        response = await transport.handle_async_request(httpx.Request("GET", "http://127.0.0.1"))
        task = asyncio.create_task(response.aclose())
        await closing.wait()
        task.cancel()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()


async def test_cancelled_transport_shutdown_finishes_pool_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closing, resume, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def handle(pool: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"fixture")

    async def close(pool: httpx.AsyncHTTPTransport) -> None:
        closing.set()
        await resume.wait()
        closed.set()

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "aclose", close)
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    routed = RoutedTransport(gate)
    await routed.handle_async_request(httpx.Request("GET", "http://127.0.0.1"))
    shutdown = asyncio.create_task(routed.aclose())
    await closing.wait()
    shutdown.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await shutdown
    assert closed.is_set()
    with pytest.raises(RuntimeError, match="closed"):
        await routed._pool(ResolvedRoute("fixed", identity=gate.settings.policy_hash))
