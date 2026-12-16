"""A saved policy can replace a listener while an admitted body is still on the wire."""

import asyncio
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from hearth.config import PolicySettings, Settings
from hearth.egress.credentials import ProxyCredentials
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import ResolvedRoute
from hearth.egress.transport import RoutedTransport
from hearth.policy.gate import PolicyGate
from hearth.request_context import Job, request_scope
from tests.support.auth_proxy import PASSWORD, USERNAME, AuthProxy


@pytest.mark.parametrize("route,job", [("fixed", "crawl"), ("other", "crawl"), ("fixed", "batch")])
async def test_policy_save_during_proxied_body(
    route: str, job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def credentials(reference: str) -> ProxyCredentials:
        return ProxyCredentials(username=SecretStr(USERNAME), password=SecretStr(PASSWORD))

    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", credentials)
    finish = asyncio.Event()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\none")
            await writer.drain()
            await finish.wait()
            writer.write(b"two")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with AuthProxy("http", (port,)) as proxy:
            config = {"proxy": proxy.url, "credentials": "keychain:synthetic-proxy"}
            gate = PolicyGate(
                Settings(
                    policy_defaults=PolicySettings(allow_private_hosts=True),
                    routing={"crawl": "fixed"},
                    egress={"fixed": config, "other": config},
                )
            )
            routed = RoutedTransport(gate)
            with request_scope("crawl"):
                async with httpx.AsyncClient(transport=routed) as client:
                    url = f"http://127.0.0.1:{port}/"
                    async with (
                        client.stream("GET", url) as response,
                        client.stream("GET", url) as sibling,
                    ):
                        old = response.extensions["hearth_proxy"].bridge
                        assert sibling.extensions["hearth_proxy"].bridge is old
                        body = response.aiter_raw()
                        assert await anext(body) == b"one"
                        identity = gate.settings.policy_hash
                        try:
                            (tmp_path / "machine-policy.toml").write_text(
                                '[[policy]]\nhost="unrelated.example"\ndeny=true\n',
                                encoding="utf-8",
                            )
                            assert await gate.refresh_policy()
                            assert identity != gate.settings.policy_hash
                            with request_scope(job):
                                await routed._pool(
                                    ResolvedRoute(route, identity=gate.settings.policy_hash)
                                )
                            with pytest.raises(EgressUnavailable):
                                await routed._pool(ResolvedRoute("fixed", identity=identity))
                            await sibling.aclose()  # One lease leaves while the other still reads.
                            # Make the old listener observe the save before the final bytes.
                            with pytest.raises(EgressUnavailable):
                                old.check()
                        finally:
                            finish.set()
                        assert [part async for part in body] == [b"two"]
                    assert old._server is not None and not old._server.is_serving()


async def test_replacement_closes_outside_the_pool_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = PolicyGate(Settings())
    entered, resume = asyncio.Event(), asyncio.Event()
    async with RoutedTransport(gate) as routed:
        old, _ = await routed._pool(ResolvedRoute("fixed", identity=gate.settings.policy_hash))
        close = old.close

        async def held_close() -> None:
            entered.set()
            await resume.wait()
            await close()

        monkeypatch.setattr(old, "close", held_close)
        gate.settings = gate.settings.model_copy(
            update={"policy_defaults": PolicySettings(default_min_interval_s=1.25)}
        )
        route = ResolvedRoute("fixed", identity=gate.settings.policy_hash)
        replacing = asyncio.create_task(routed._pool(route))
        try:
            async with asyncio.timeout(3):
                await entered.wait()
                assert not routed._lock.locked(), "pool lock held while closing old listener"
                with request_scope("batch"):
                    await routed._pool(route)
        finally:
            resume.set()
            await replacing


async def test_shutdown_joins_detached_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = PolicyGate(Settings())
    routed = RoutedTransport(gate)
    old, _ = await routed._pool(ResolvedRoute("fixed", identity=gate.settings.policy_hash))
    entered, resume, direct_closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    close = old.close

    async def held_close() -> None:
        entered.set()
        await resume.wait()
        await close()

    returned = asyncio.Event()
    shutdown_pools = routed._close

    async def observe_shutdown() -> None:
        await shutdown_pools()
        returned.set()

    monkeypatch.setattr(routed, "_close", observe_shutdown)

    async def close_direct() -> None:
        direct_closed.set()

    monkeypatch.setattr(old, "close", held_close)
    monkeypatch.setattr(routed._direct, "aclose", close_direct)
    gate.settings = gate.settings.model_copy(
        update={"policy_defaults": PolicySettings(default_min_interval_s=1.25)}
    )
    replacement = asyncio.create_task(
        routed._pool(ResolvedRoute("fixed", identity=gate.settings.policy_hash))
    )
    try:
        async with asyncio.timeout(3):
            await entered.wait()
            shutdown = asyncio.create_task(routed.aclose())
            await direct_closed.wait()
            assert not returned.is_set()
    finally:
        resume.set()
        await routed.aclose()
        await asyncio.gather(replacement, return_exceptions=True)
    await shutdown
    assert old._server is not None and not old._server.is_serving()
