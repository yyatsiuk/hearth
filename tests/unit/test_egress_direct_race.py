"""Policy changes during connection preparation cannot leak a required route directly."""

import asyncio

import httpx
import pytest

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.egress.errors import EgressUnavailable
from hearth.egress.transport import RoutedTransport
from hearth.policy.gate import PolicyGate


@pytest.mark.parametrize("phase", ["dns", "retry"])
async def test_required_route_after_resolution_prevents_direct_physical_send(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            egress={"fixed": {"proxy": "http://127.0.0.1:9"}},
        )
    )
    sent: list[str] = []

    def require_proxy() -> None:
        gate.settings = gate.settings.model_copy(
            update={"policy": (HostPolicy(host="example-forum.com", egress="fixed"),)}
        )

    async def resolve(host: str) -> tuple[str, ...]:
        if phase == "dns":
            require_proxy()
        return ("127.0.0.1", "127.0.0.2")

    async def physical(
        transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        sent.append(request.url.host)
        if phase == "retry" and len(sent) == 1:
            require_proxy()
            raise httpx.ConnectError("Synthetic first address failed")
        return httpx.Response(200, content=b"Unexpected direct content")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", physical)
    async with RoutedTransport(gate) as transport:
        transport._direct._resolver = resolve
        with pytest.raises(EgressUnavailable) as error:
            await transport.handle_async_request(httpx.Request("GET", "http://example-forum.com/"))
    assert error.value.route == "fixed"
    assert sent == ([] if phase == "dns" else ["127.0.0.1"])


@pytest.mark.parametrize(
    "phase", ["connection.connect_tcp.complete", "http11.send_request_headers.started"]
)
async def test_direct_route_change_during_connection_never_writes_origin_headers(
    phase: str,
) -> None:
    received: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            received.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            egress={"fixed": {"proxy": "http://127.0.0.1:9"}},
        )
    )
    changed = False

    async def trace(event: str, info: dict[str, object]) -> None:
        nonlocal changed
        if event == phase:
            changed = True
            gate.settings = gate.settings.model_copy(
                update={"routing": gate.settings.routing.model_copy(update={"scrape": "fixed"})}
            )

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
        async with httpx.AsyncClient(transport=RoutedTransport(gate), trust_env=False) as client:
            with pytest.raises(EgressUnavailable) as error:
                await client.get(url, extensions={"trace": trace})
        assert error.value.route == "fixed" and changed
        assert not received
