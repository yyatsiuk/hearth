"""Policy changes while a managed HTTP bridge is serving a partial response."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from hearth.config import Settings
from hearth.egress.bridge import ProxyBridge
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute, resolve_route
from hearth.egress.transport import RoutedTransport
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_context import Job

PUBLIC_IP = "93.184.216.34"


@dataclass(frozen=True)
class Stream:
    client: httpx.AsyncClient
    url: str
    body: AsyncIterator[bytes]
    gate: PolicyGate
    next_chunk: asyncio.Event
    disconnected: asyncio.Event


@asynccontextmanager
async def admitted_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pinned: str = "127.0.0.1",
    private: bool = True,
) -> AsyncIterator[Stream]:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    config = tmp_path / "config.toml"
    config.write_text(
        f"[policy_defaults]\nallow_private_hosts = {str(private).lower()}\n", encoding="utf-8"
    )
    gate = PolicyGate(
        Settings(routing={"scrape": "fixed"}, egress={"fixed": {"proxy": "http://127.0.0.1"}}),
        resolver=AsyncMock(return_value=(pinned,)),
    )
    next_chunk, disconnected = asyncio.Event(), asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\na")
            await writer.drain()
            await next_chunk.wait()
            writer.write(b"b")
            await writer.drain()
            await reader.read()  # The origin withholds the final byte until its peer leaves.
        finally:
            disconnected.set()
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"http://stream.example.test:{port}/body"

        async def tunnel(
            route: ResolvedRoute, address: str, target_port: int, _gate: Gatekeeper
        ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            assert (route.name, address, target_port) == ("fixed", pinned, port)
            # Stand in for the upstream proxy only. The managed listener and body use TCP.
            return await asyncio.open_connection("127.0.0.1", port)

        monkeypatch.setattr("hearth.egress.bridge.open_tunnel", tunnel)
        async with (
            httpx.AsyncClient(transport=RoutedTransport(gate)) as client,
            client.stream("GET", url) as response,
        ):
            body = response.aiter_raw()
            assert await anext(body) == b"a"
            try:
                yield Stream(client, url, body, gate, next_chunk, disconnected)
            finally:
                next_chunk.set()


def deny(tmp_path: Path, host: str) -> None:
    (tmp_path / "machine-policy.toml").write_text(
        f'[[policy]]\nhost="{host}"\ndeny=true\n', encoding="utf-8"
    )


async def test_sibling_denied_during_proxy_setup_preserves_admitted_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with admitted_body(tmp_path, monkeypatch) as stream:
        sibling = stream.url.replace("stream.example.test", "sibling.example.test")
        refused = asyncio.Event()

        async def select(gate: Gatekeeper, url: str, job: Job) -> ResolvedRoute:
            assert url == sibling
            deny(tmp_path, "sibling.example.test")
            try:
                return await resolve_route(gate, url, job)
            except PermissionError:
                refused.set()
                raise

        monkeypatch.setattr("hearth.egress.bridge.resolve_route", select)
        with pytest.raises(EgressUnavailable):
            await stream.client.get(sibling)
        assert refused.is_set()
        stream.next_chunk.set()
        assert await anext(stream.body) == b"b"


async def test_watcher_disconnects_stalled_body_when_pinned_address_is_revoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with admitted_body(tmp_path, monkeypatch) as stream:
        deny(tmp_path, "unrelated.example.test")
        assert await stream.gate.refresh_policy()
        stream.next_chunk.set()
        assert await anext(stream.body) == b"b"
        assert not stream.disconnected.is_set()
        monkeypatch.setattr(stream.gate, "_resolver", AsyncMock(return_value=(PUBLIC_IP,)))
        (tmp_path / "config.toml").write_text(
            "[policy_defaults]\nallow_private_hosts=false\n", encoding="utf-8"
        )
        assert await stream.gate.refresh_policy()
        assert (await stream.gate.allows(stream.url)).allowed  # A new connection is still allowed.
        assert not stream.gate.address_allowed("127.0.0.1")
        # No client reads or origin writes after revocation: the watcher must close the socket.
        async with asyncio.timeout(3):
            await stream.disconnected.wait()
        with pytest.raises(EgressUnavailable):
            await anext(stream.body)


async def test_admitted_body_uses_pinned_peer_after_dns_cache_expires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with admitted_body(tmp_path, monkeypatch, pinned=PUBLIC_IP, private=False) as stream:
        stream.gate._answers.clear()
        lookup = AsyncMock(side_effect=OSError("fixture DNS unavailable"))
        monkeypatch.setattr(stream.gate, "_resolver", lookup)
        deny(tmp_path, "unrelated.example.test")
        assert await stream.gate.refresh_policy()
        stream.next_chunk.set()
        assert await anext(stream.body) == b"b"
        lookup.assert_not_awaited()


@pytest.mark.parametrize("pinned", ["127.0.0.1", PUBLIC_IP])
async def test_chunk_checks_actual_pinned_address_before_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: str
) -> None:
    # No watcher can revoke the tunnel first. Only the check before yielding bytes can refuse it.
    monkeypatch.setattr(ProxyBridge, "_watch_policy", AsyncMock())
    async with admitted_body(tmp_path, monkeypatch, pinned=pinned) as stream:
        monkeypatch.setattr(stream.gate, "_resolver", AsyncMock(return_value=(PUBLIC_IP,)))
        (tmp_path / "config.toml").write_text(
            "[policy_defaults]\nallow_private_hosts=false\n", encoding="utf-8"
        )
        assert await stream.gate.refresh_policy()
        assert (await stream.gate.allows(stream.url)).allowed
        stream.next_chunk.set()
        if pinned == PUBLIC_IP:
            assert await anext(stream.body) == b"b"
        else:
            with pytest.raises(EgressUnavailable):
                await anext(stream.body)
