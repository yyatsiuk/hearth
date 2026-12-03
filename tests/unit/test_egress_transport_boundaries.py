"""Required routes retain their failure kind across HTTPX's streamed response boundary."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
import pytest
from pydantic import SecretStr

from hearth.config import PolicySettings, Settings
from hearth.egress.bridge import ProxyBridge
from hearth.egress.credentials import ProxyCredentials
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute
from hearth.egress.transport import ProxyReceipt, RoutedTransport, check_response_peer
from hearth.engine.direct.client import DirectClient
from hearth.policy.gate import PolicyGate
from tests.support.auth_proxy import PASSWORD, USERNAME


@dataclass(frozen=True)
class Peer:
    address: tuple[str, int]

    def get_extra_info(self, name: str) -> tuple[str, int] | None:
        return self.address if name == "server_addr" else None


class BrokenBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"prefix"
        raise httpx.ReadError("synthetic private transport detail")


@pytest.mark.parametrize("phase", ["connect", "body"])
async def test_proxy_transport_failure_preserves_required_route(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    async def load(reference: str) -> ProxyCredentials:
        return ProxyCredentials(username=SecretStr(USERNAME), password=SecretStr(PASSWORD))

    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", load)
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            ),
            egress={
                "fixed": {"proxy": "http://127.0.0.1:1", "credentials": "keychain:synthetic-proxy"}
            },
            routing={"scrape": "fixed"},
        )
    )
    async with ProxyBridge(gate) as bridge:
        server = urlsplit(bridge.proxy["server"])
        assert server.hostname is not None and server.port is not None

        def request(request: httpx.Request) -> httpx.Response:
            if phase == "connect":
                raise httpx.ConnectError("synthetic private transport detail")
            return httpx.Response(
                200,
                stream=BrokenBody(),
                extensions={"network_stream": Peer((server.hostname, server.port))},
            )

        async def pool(
            transport: RoutedTransport, route: ResolvedRoute
        ) -> tuple[ProxyBridge, httpx.MockTransport]:
            return bridge, httpx.MockTransport(request)

        monkeypatch.setattr(RoutedTransport, "_pool", pool)
        async with DirectClient(gate) as client:
            with pytest.raises(EgressUnavailable, match="fixed") as error:
                await client.fetch("http://127.0.0.1/article", timeout=2)
        assert "private transport detail" not in str(error.value)


async def test_direct_peer_refusal_and_missing_metadata_remain_unchanged() -> None:
    gate = PolicyGate(Settings())
    for metadata in ({}, {"network_stream": Peer(("127.0.0.1", 80))}):
        with pytest.raises(PermissionError, match="private_address"):
            check_response_peer(gate, httpx.Response(200, extensions=metadata))


async def test_proxy_receipt_requires_exact_local_bridge_peer() -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    async with ProxyBridge(gate) as bridge:
        server = urlsplit(bridge.proxy["server"])
        assert server.port is not None
        response = httpx.Response(
            200,
            extensions={
                "hearth_proxy": ProxyReceipt("fixed", bridge),
                "network_stream": Peer(("127.0.0.1", server.port + 1)),
            },
        )
        with pytest.raises(EgressUnavailable, match="fixed"):
            check_response_peer(gate, response)
