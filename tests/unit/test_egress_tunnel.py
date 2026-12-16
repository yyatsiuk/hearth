"""The proxy peer and TLS identity are distinct from the guarded destination."""

import asyncio
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from hearth.config import Settings
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute
from hearth.egress.tunnel import open_tunnel
from hearth.policy.gate import PolicyGate
from tests.support.auth_proxy import AuthProxy, tls_fixture


async def test_direct_connected_peer_still_passes_private_address_guard() -> None:
    accepted = asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        accepted.set()
        assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        with pytest.raises(EgressUnavailable, match="direct"):
            await open_tunnel(
                ResolvedRoute("direct"),
                "127.0.0.1",
                server.sockets[0].getsockname()[1],
                PolicyGate(Settings()),
            )
        await asyncio.wait_for(accepted.wait(), 10)


async def test_connected_proxy_must_match_selected_proxy_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:

        async def wrong_peer(
            route: ResolvedRoute, target_ip: str, target_port: int
        ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
            return await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])

        monkeypatch.setattr("hearth.egress.tunnel._connect", wrong_peer)
        route = ResolvedRoute("fixed", proxy="http://127.0.0.2:80", proxy_addresses=("127.0.0.2",))
        with pytest.raises(EgressUnavailable, match="fixed"):
            await open_tunnel(route, "127.0.0.1", 80, PolicyGate(Settings()))


@pytest.mark.parametrize("trusted", [False, True])
async def test_https_proxy_certificate_and_configured_name_are_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trusted: bool
) -> None:
    context, certificate = tls_fixture(tmp_path)
    if trusted:
        monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    async with AuthProxy("https", (), ssl_context=context) as upstream:
        endpoint = upstream.url
        if trusted:
            endpoint = f"https://wrong.example.invalid:{urlsplit(endpoint).port}"
        route = ResolvedRoute("fixed", proxy=endpoint, proxy_addresses=("127.0.0.1",))
        with pytest.raises(EgressUnavailable, match="fixed"):
            await open_tunnel(route, "127.0.0.1", 80, PolicyGate(Settings()))
        assert upstream.auth_attempts == 0 and not upstream.targets
