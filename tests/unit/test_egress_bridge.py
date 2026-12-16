"""Local socket coverage for authenticated routing and fail-closed bridge behavior."""

import asyncio
import base64
import json
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Literal
from urllib.parse import urlsplit

import httpx
import pytest
from pydantic import SecretStr

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.egress import tunnel
from hearth.egress.bridge import ProxyBridge
from hearth.egress.credentials import ProxyCredentials
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from tests.support.auth_proxy import PASSWORD, USERNAME, AuthProxy


@asynccontextmanager
async def origin(
    ssl_context: ssl.SSLContext | None = None,
) -> AsyncIterator[tuple[str, list[bytes]]]:
    requests: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 14\r\nConnection: close\r\n\r\nowned response"
            )
            await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(serve, "127.0.0.1", 0, ssl=ssl_context) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"{'https' if ssl_context else 'http'}://127.0.0.1:{port}/article", requests


def proxy(bridge: ProxyBridge) -> httpx.Proxy:
    config = bridge.proxy
    return httpx.Proxy(config["server"], auth=(config["username"], config["password"]))


async def tunnel_to(
    bridge: ProxyBridge, site: asyncio.Server
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    server = urlsplit(bridge.proxy["server"])
    reader, writer = await asyncio.open_connection(server.hostname, server.port)
    token = base64.b64encode(
        f"{bridge.proxy['username']}:{bridge.proxy['password']}".encode()
    ).decode()
    target = f"127.0.0.1:{site.sockets[0].getsockname()[1]}"
    writer.write(
        f"CONNECT {target} HTTP/1.1\r\nProxy-Authorization: Basic {token}\r\n\r\n".encode()
    )
    await writer.drain()
    assert b"200" in await reader.readuntil(b"\r\n\r\n")
    return reader, writer


@pytest.fixture
def synthetic_credentials(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    references: list[str] = []

    async def load(reference: str) -> ProxyCredentials:
        references.append(reference)
        return ProxyCredentials(username=SecretStr(USERNAME), password=SecretStr(PASSWORD))

    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", load)
    return references


def routed_gate(endpoint: str, *, private: bool = True) -> PolicyGate:
    return PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=private),
            egress={"fixed": {"proxy": endpoint, "credentials": "keychain:synthetic-proxy"}},
            routing={"scrape": "fixed"},
        )
    )


@pytest.mark.parametrize("kind", ["http", "socks5"])
async def test_rejected_upstream_auth_cannot_fall_back_direct(
    kind: Literal["http", "socks5"], synthetic_credentials: list[str]
) -> None:
    async with origin() as (url, requests):
        port = urlsplit(url).port
        assert port is not None
        async with (
            AuthProxy(kind, (port,)) as upstream,
            ProxyBridge(routed_gate(upstream.url)) as bridge,
        ):
            upstream.reject_auth = True
            async with httpx.AsyncClient(proxy=proxy(bridge), trust_env=False) as client:
                result = await client.get(url)
            assert result.status_code == 502 and result.content == b""
            assert upstream.auth_attempts == 1 and not upstream.targets and not requests
            with pytest.raises(EgressUnavailable, match="fixed"):
                bridge.check()
            assert bridge.failure is not None
            detail = bridge.failure.diagnostics
            assert detail["hop_host"] == "127.0.0.1"
            assert detail["bridge_phase"] == "open_tunnel"
            assert detail["cause"] == "ValueError"
            assert 0 <= detail["bridge_ms"] < 10_000
            assert USERNAME not in json.dumps(detail) and PASSWORD not in json.dumps(detail)
            assert USERNAME not in str(bridge.failure) and PASSWORD not in str(bridge.failure)


async def test_private_target_is_refused_before_proxy_or_credentials(
    synthetic_credentials: list[str],
) -> None:
    async with origin() as (url, requests):
        port = urlsplit(url).port
        assert port is not None
        async with (
            AuthProxy("http", (port,)) as upstream,
            ProxyBridge(routed_gate(upstream.url, private=False)) as bridge,
        ):
            async with httpx.AsyncClient(proxy=proxy(bridge), trust_env=False) as client:
                result = await client.get(url)
            assert result.status_code == 502
            assert not upstream.targets and not requests and not synthetic_credentials
            assert upstream.auth_attempts == 0


@pytest.mark.parametrize("direct_only", [False, True])
async def test_policy_change_closes_existing_connect_tunnel(direct_only: bool) -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    async with origin() as (url, requests), ProxyBridge(gate, direct_only=direct_only) as bridge:
        server = urlsplit(bridge.proxy["server"])
        reader, writer = await asyncio.open_connection(server.hostname, server.port)
        token = base64.b64encode(
            f"{bridge.proxy['username']}:{bridge.proxy['password']}".encode()
        ).decode()
        writer.write(
            (
                f"CONNECT {urlsplit(url).netloc} HTTP/1.1\r\n"
                f"Proxy-Authorization: Basic {token}\r\n\r\n"
            ).encode()
        )
        await writer.drain()
        assert b"200" in await reader.readuntil(b"\r\n\r\n")
        gate.settings = gate.settings.model_copy(
            update={"policy": (HostPolicy(host="127.0.0.1", deny=True),)}
        )
        with pytest.raises(EgressUnavailable):
            bridge.check()
        async with asyncio.timeout(1):
            assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()
        assert not requests


async def test_policy_change_cancels_inflight_upstream_setup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entering, cancelled = asyncio.Event(), asyncio.Event()

    async def stalled(
        route: ResolvedRoute, address: str, port: int, gate: Gatekeeper
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        entering.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        raise AssertionError("Revoked setup cannot continue")

    monkeypatch.setattr("hearth.egress.bridge.open_tunnel", stalled)
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    async with (
        origin() as (url, _),
        ProxyBridge(gate) as bridge,
        httpx.AsyncClient(proxy=proxy(bridge), trust_env=False) as client,
    ):
        pending = asyncio.create_task(client.get(url))
        try:
            await asyncio.wait_for(entering.wait(), 10)
            gate.settings = gate.settings.model_copy(
                update={"policy": (HostPolicy(host="127.0.0.1", deny=True),)}
            )
            with pytest.raises(EgressUnavailable):
                bridge.check()
            await asyncio.wait_for(cancelled.wait(), 10)
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


async def test_refused_direct_destination_does_not_poison_the_bridge(monkeypatch) -> None:
    connect = tunnel._connect

    async def refuse_one(route, target_ip, target_port):
        if target_port == 1:
            raise ConnectionRefusedError()
        return await connect(route, target_ip, target_port)

    monkeypatch.setattr(tunnel, "_connect", refuse_one)
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    url = "http://127.0.0.1:1/page"
    async with (
        origin() as (good, _),
        ProxyBridge(gate) as bridge,
        httpx.AsyncClient(proxy=proxy(bridge), trust_env=False) as client,
    ):
        assert (await client.get(url)).status_code == 502
        bridge.check()
        assert (failure := bridge.refusal(url)) and failure.kind == "connection_refused"
        assert (await client.get(good)).text == "owned response"


async def test_close_does_not_wait_for_an_idle_tunnel_the_site_keeps_open() -> None:
    # Python 3.12's Server.wait_closed waits for every open connection. A recovery read's
    # bridge closed after a page was read but waited for the site to drop its idle
    # keep-alive tunnel: 28-36 s of a FlightAware and a TickPick read (2026-11-26).
    held: list[asyncio.StreamWriter] = []

    async def keep_open(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)
        await reader.read()

    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    site = await asyncio.start_server(keep_open, "127.0.0.1", 0)
    bridge = await ProxyBridge(gate).start()
    reader, writer = await tunnel_to(bridge, site)
    try:
        async with asyncio.timeout(1):
            await bridge.close()
            assert await reader.read() == b""
    finally:
        # A failing close leaves the tunnel open; end it so the test cannot hang.
        for stream in (writer, *held):
            stream.transport.abort()
        site.close()


async def test_a_download_outlasts_the_idle_limit_while_the_client_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each direction had its own timer, so the browser's silence during a long download
    # closed the tunnel after 60 s with bytes still arriving (benchmark 3's long PDFs).
    monkeypatch.setattr(tunnel, "IDLE_S", 0.4)

    async def send_slowly(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError):
            for _ in range(16):
                writer.write(b"x" * 100)
                await writer.drain()
                await asyncio.sleep(0.05)
        writer.close()

    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    async with await asyncio.start_server(send_slowly, "127.0.0.1", 0) as site:
        bridge = await ProxyBridge(gate).start()
        reader, writer = await tunnel_to(bridge, site)
        try:
            async with asyncio.timeout(5):
                assert len(await reader.read()) == 1600
        finally:
            writer.transport.abort()
            await bridge.close()


async def test_a_tunnel_silent_in_both_directions_closes_at_the_idle_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tunnel, "IDLE_S", 0.2)

    async def stay_silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    async with await asyncio.start_server(stay_silent, "127.0.0.1", 0) as site:
        bridge = await ProxyBridge(gate).start()
        reader, writer = await tunnel_to(bridge, site)
        try:
            async with asyncio.timeout(5):
                assert await reader.read() == b""
        finally:
            writer.transport.abort()
            await bridge.close()


async def test_direct_browser_keeps_reading_when_one_origin_is_unreachable(monkeypatch) -> None:
    connect = tunnel._connect

    async def unreachable(route, address, port):
        if port == 1:
            raise OSError("Fixture network unavailable")
        return await connect(route, address, port)

    monkeypatch.setattr(tunnel, "_connect", unreachable)
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    url = "http://127.0.0.1:1/style.css"
    async with (
        origin() as (good, requests),
        ProxyBridge(gate, direct_only=True) as bridge,
        httpx.AsyncClient(proxy=proxy(bridge), trust_env=False) as client,
    ):
        assert (await client.get(url)).status_code == 502
        assert (await client.get(good)).content == b"owned response"
        assert requests and not bridge.failure
        assert isinstance(bridge.refusal(url), EgressUnavailable)


@pytest.mark.parametrize("direct", [True, False], ids=["direct-browser", "required-proxy"])
async def test_unsupported_upgrade_on_a_browser_relay(direct: bool) -> None:
    async with origin() as (article, requests):
        port = urlsplit(article).port
        assert port is not None
        async with AuthProxy("http", (port,)) as upstream:
            gate = (
                PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
                if direct
                else routed_gate(upstream.url)
            )
            async with (
                ProxyBridge(gate, direct_only=direct) as bridge,
                httpx.AsyncClient(proxy=proxy(bridge), trust_env=False) as client,
            ):
                assert (
                    await client.get(article, headers={"Upgrade": "websocket"})
                ).status_code == 502
                assert not requests and not upstream.targets
                if direct:
                    bridge.check()
                    assert (await client.get(article)).text == "owned response"
                else:
                    with pytest.raises(EgressUnavailable, match="fixed"):
                        bridge.check()
