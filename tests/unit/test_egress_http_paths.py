"""Production HTTP clients route discovery, adapter requests and provider API calls."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
import pytest
from pydantic import SecretStr

from hearth.config import HostPolicy, PolicySettings, Settings
from hearth.crawl.run import SiteReader
from hearth.egress.credentials import ProxyCredentials
from hearth.engine.adapters.fetch import FetchContext
from hearth.engine.adapters.reddit_auth import application_token
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope
from tests.support.auth_proxy import PASSWORD, USERNAME, AuthProxy
from tests.support.fake_firecrawl import (
    KEY,
)


@pytest.fixture(autouse=True)
def synthetic_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async def load(reference: str) -> ProxyCredentials:
        return ProxyCredentials(username=SecretStr(USERNAME), password=SecretStr(PASSWORD))

    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", load)
    monkeypatch.setenv("HEARTH_TEST_FIRECRAWL_KEY", KEY)


def configured(endpoint: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "policy_defaults": PolicySettings(
            allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
        ),
        "egress": {"fixed": {"proxy": endpoint, "credentials": "keychain:synthetic-proxy"}},
        "routing": {"batch": "fixed", "crawl": "fixed"},
    }
    return Settings.model_validate(values | overrides)


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@asynccontextmanager
async def local_http(*, redirect: str | None = None) -> AsyncIterator[tuple[str, list[Request]]]:
    requests: list[Request] = []
    root = ""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            first, *lines = head[:-4].split("\r\n")
            method, path, _ = first.split(" ")
            headers = {
                key.lower(): value.strip() for key, value in (line.split(":", 1) for line in lines)
            }
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            requests.append(Request(method, path, headers, body))
            content_type, status, extra = "application/json", 200, ""
            if redirect:
                status, payload, extra = 302, b"", f"Location: {redirect}\r\n"
            elif path == "/robots.txt":
                content_type, payload = (
                    "text/plain",
                    f"User-agent: *\nAllow: /\nSitemap: {root}sitemap.xml".encode(),
                )
            elif path == "/sitemap.xml":
                content_type, payload = (
                    "application/xml",
                    f"<urlset><url><loc>{root}guide</loc></url></urlset>".encode(),
                )
            elif path == "/sitemap_index.xml":
                status, payload = 404, b""
            elif path == "/token":
                payload = b'{"access_token":"synthetic-bearer","token_type":"bearer"}'
            else:
                payload = b'{"message":"routed adapter"}'
            writer.write(
                (
                    f"HTTP/1.1 {status} Fixture\r\nContent-Type: {content_type}\r\n"
                    f"Content-Length: {len(payload)}\r\nConnection: close\r\n{extra}\r\n"
                ).encode()
                + payload
            )
            await writer.drain()
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        root = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
        yield root, requests


async def no_browser(url: str) -> RawResource:
    raise AssertionError("HTTP adapter must not use a browser")


@pytest.mark.parametrize("kind", ["direct", "discovery"])
async def test_redirect_selects_each_host_route_and_does_not_forward_credentials(kind: str) -> None:
    async with local_http() as (destination, received):
        target = destination.replace("127.0.0.1", "second.example")
        async with local_http(redirect=target) as (source, original):
            first_port, second_port = urlsplit(source).port, urlsplit(destination).port
            assert first_port is not None and second_port is not None
            async with (
                AuthProxy("http", (first_port,)) as first,
                AuthProxy("socks5", (second_port,)) as second,
            ):
                configuration = configured(
                    first.url,
                    egress={
                        "fixed": {"proxy": first.url, "credentials": "keychain:synthetic-proxy"},
                        "other": {"proxy": second.url, "credentials": "keychain:synthetic-proxy"},
                    },
                    policy=(HostPolicy(host="second.example", egress="other"),),
                )

                async def resolve(host: str) -> tuple[str, ...]:
                    assert host in {"first.example", "second.example"}
                    return ("127.0.0.1",)

                gate = PolicyGate(configuration, resolver=resolve)
                url = source.replace("127.0.0.1", "first.example")
                with request_scope("batch"):
                    if kind == "direct":
                        async with DirectClient(gate) as client:
                            result = await client.fetch(
                                url, timeout=5, headers={"Authorization": "Bearer synthetic-origin"}
                            )
                            assert result.final_url == target
                    else:
                        reader = SiteReader(gate=gate)
                        try:
                            assert (
                                await reader.fetch(url, url, cross_host_redirects=True)
                            ).status == 200
                        finally:
                            await reader.close()
                assert first.targets == (("127.0.0.1", first_port),)
                assert second.targets == (("127.0.0.1", second_port),)
                assert len(original) == len(received) == 1
                assert "authorization" not in received[0].headers
                assert received[0].headers["host"].startswith("second.example:")


async def test_oauth_post_inherits_routed_client_with_local_endpoint_substitution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with local_http() as (root, requests):
        original = httpx.AsyncClient.stream

        def local_endpoint(
            client: httpx.AsyncClient, method: str, url: str, **kwargs: object
        ) -> AbstractAsyncContextManager[httpx.Response]:
            assert url == "https://www.reddit.com/api/v1/access_token"
            return original(client, method, root + "token", **kwargs)

        monkeypatch.setattr(httpx.AsyncClient, "stream", local_endpoint)
        port = urlsplit(root).port
        assert port is not None
        async with AuthProxy("http", (port,)) as upstream:
            configuration = configured(
                upstream.url,
                adapters={
                    "reddit": {"client_id": "synthetic-id", "client_secret": "synthetic-secret"}
                },
            )
            gate = PolicyGate(configuration)
            async with DirectClient(gate) as direct:
                context = FetchContext(
                    root, direct, gate, no_browser, configuration, time.monotonic() + 5
                )
                with request_scope("batch"):
                    assert await application_token(context) == "synthetic-bearer"
            assert upstream.targets == (("127.0.0.1", port),)
            assert (
                requests[0].method == "POST"
                and requests[0].body == b"grant_type=client_credentials"
            )
            assert requests[0].headers["authorization"].startswith("Basic ")
            assert "proxy-authorization" not in requests[0].headers
