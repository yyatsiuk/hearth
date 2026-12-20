"""Real native requests use the guarded relay, including TLS and redirected routes."""

import asyncio
from urllib.parse import urlsplit

import pytest

pytest.importorskip("curl_cffi")

from hearth.config import HostPolicy, Settings
from hearth.engine.impersonate.client import BrowserHTTPClient
from hearth.policy.gate import PolicyGate
from tests.support.auth_proxy import AuthProxy, tls_fixture
from tests.support.browser_http_site import resource_site
from tests.support.probe_site import serve
from tests.unit.test_egress_http_paths import configured, local_http, synthetic_credentials

__all__ = ["synthetic_credentials"]


def local_settings(**overrides):
    return Settings.model_validate(
        {
            "policy_defaults": {
                "allow_private_hosts": True,
                "default_min_interval_s": 0,
                "default_jitter_s": 0,
            },
            **overrides,
        }
    )


async def test_native_tls_verifies_certificate_and_hides_proxy_auth(tmp_path):
    tls, cert = tls_fixture(tmp_path)
    with serve(tls) as origin:
        origin.html["/notes.txt"] = "The requested content."
        url = origin.url("/notes.txt", host="127.0.0.1")
        async with BrowserHTTPClient(PolicyGate(local_settings()), verify=str(cert)) as client:
            response = await client.fetch(url, timeout=3)
        assert response.status == 200 and response.body == b"The requested content."
        headers = {key.lower(): value for key, value in origin.requests[0][1].items()}
        assert "Chrome/152" in headers["user-agent"]
        assert "proxy-authorization" not in headers


async def test_native_redirect_reselects_route_and_strips_origin_credentials():
    async with local_http() as (destination, received):
        target = destination.replace("127.0.0.1", "second.example")
        async with local_http(redirect=target) as (source, original):
            ports = (urlsplit(source).port, urlsplit(destination).port)
            async with (
                AuthProxy("http", (ports[0],)) as first,
                AuthProxy("socks5", (ports[1],)) as second,
            ):
                settings = configured(
                    first.url,
                    routing={"scrape": "fixed"},
                    egress={
                        "fixed": {"proxy": first.url, "credentials": "keychain:synthetic-proxy"},
                        "other": {"proxy": second.url, "credentials": "keychain:synthetic-proxy"},
                    },
                    policy=(HostPolicy(host="second.example", egress="other"),),
                )

                async def resolve(host):
                    assert host in {"first.example", "second.example"}
                    return ("127.0.0.1",)

                async with BrowserHTTPClient(PolicyGate(settings, resolver=resolve)) as client:
                    result = await client.fetch(
                        source.replace("127.0.0.1", "first.example"),
                        timeout=3,
                        headers={"Authorization": "Bearer synthetic-origin", "Cookie": "a=b"},
                    )
                assert result.final_url == target and result.status == 200
                assert len(original) == len(received) == 1
                assert "authorization" not in received[0].headers
                assert "cookie" not in received[0].headers
                assert "proxy-authorization" not in received[0].headers
                assert first.targets == (("127.0.0.1", ports[0]),)
                assert second.targets == (("127.0.0.1", ports[1]),)


async def test_native_private_redirect_is_rejected_before_contact():
    async with local_http() as (destination, received):
        target = destination.replace("127.0.0.1", "example-forum.com")
        async with local_http(redirect=target) as (source, _):
            settings = local_settings(policy=[{"host": "example-forum.com", "deny": True}])
            async with BrowserHTTPClient(PolicyGate(settings)) as client:
                with pytest.raises(PermissionError):
                    await client.fetch(source, timeout=3)
            assert received == []


@pytest.mark.parametrize("encoding", ["gzip", "zstd"])
async def test_native_decoded_cap_aborts_through_tls_bridge(tmp_path, encoding):
    tls, cert = tls_fixture(tmp_path)
    async with (
        resource_site(tls) as (root, _, _, _),
        BrowserHTTPClient(PolicyGate(local_settings()), verify=str(cert)) as client,
    ):
        with pytest.raises(ValueError, match="size cap"):
            await client.fetch(root + "/large/" + encoding, timeout=3, max_bytes=8192)


async def test_cancel_and_rate_headers_close_native_tls_requests(tmp_path):
    tls, cert = tls_fixture(tmp_path)
    async with resource_site(tls) as (root, _, started, gone):
        gate = PolicyGate(local_settings())
        async with BrowserHTTPClient(gate, verify=str(cert)) as client:
            task = asyncio.create_task(client.fetch(root + "/slow.txt", timeout=3))
            await asyncio.wait_for(started.wait(), 10)
            assert "127.0.0.1" not in gate._pending_dispatch
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(gone.wait(), 10)
    async with (
        resource_site(tls) as (root, _, _, gone),
        BrowserHTTPClient(PolicyGate(local_settings()), verify=str(cert)) as client,
    ):
        raw = await asyncio.wait_for(client.fetch(root + "/rate.txt", timeout=3), 2)
        assert raw.status == 429 and raw.headers["retry-after"] == "0" and not raw.body
        await asyncio.wait_for(gone.wait(), 10)


async def test_no_proxy_wildcard_cannot_bypass_selected_route(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    async with local_http() as (root, received):
        port = urlsplit(root).port
        async with AuthProxy("http", (port,)) as proxy:
            settings = configured(proxy.url, routing={"scrape": "fixed"})
            async with BrowserHTTPClient(PolicyGate(settings)) as client:
                assert (await client.fetch(root, timeout=3)).status == 200
            assert proxy.targets == (("127.0.0.1", port),)
            assert "proxy-hearth-dispatch" not in received[0].headers


async def test_retry_after_on_redirect_is_followed_after_its_wait():
    with serve() as origin:
        origin.html["/first.txt"] = ""
        origin.statuses["/first.txt"] = 302
        origin.headers["/first.txt"] = {"Location": "/next.txt", "Retry-After": "0"}
        origin.html["/next.txt"] = "Followed"
        async with BrowserHTTPClient(PolicyGate(local_settings())) as client:
            raw = await client.fetch(origin.url("/first.txt", host="127.0.0.1"), timeout=3)
        assert raw.status == 200 and raw.body == b"Followed"
        assert [path for path, _ in origin.requests] == ["/first.txt", "/next.txt"]


@pytest.mark.parametrize("status", [429, 503])
async def test_native_cooldown_uses_response_status(status):
    with serve() as origin:
        origin.statuses["/maintenance.txt"] = status
        origin.headers["/maintenance.txt"] = {"Retry-After": "3600"}
        url = origin.url("/maintenance.txt", host="127.0.0.1")
        sibling = origin.url("/other.txt", host="127.0.0.1")
        gate = PolicyGate(local_settings())
        async with BrowserHTTPClient(gate) as client:
            assert (await client.fetch(url, timeout=3)).status == status
        deadline = asyncio.get_running_loop().time() + 30
        pause = gate.cooldown_past(url, deadline)
        assert pause and pause.address == (url if status == 503 else None)
        assert bool(gate.cooldown_past(sibling, deadline)) == (status == 429)


@pytest.mark.parametrize("secure", [False, True])
async def test_dispatch_matches_default_port_and_pathless_url(tmp_path, monkeypatch, secure):
    tls, cert = tls_fixture(tmp_path)
    async with resource_site(tls if secure else None) as (root, requests, _, _):
        port = urlsplit(root).port

        async def tunnel(route, address, requested_port, gate):
            assert requested_port == (443 if secure else 80)
            return await asyncio.open_connection("127.0.0.1", port)

        monkeypatch.setattr("hearth.egress.bridge.open_tunnel", tunnel)
        async with BrowserHTTPClient(PolicyGate(local_settings()), verify=str(cert)) as client:
            url = "https://localhost/file.txt" if secure else "http://localhost"
            raw = await client.fetch(url, timeout=3)
        assert raw.status == 200 and len(requests) == 1
