"""Real loopback connections prove routing and absence of a direct fallback."""

from urllib.parse import urlsplit

import pytest
from pydantic import SecretStr

from hearth.config import PolicySettings, Settings
from hearth.egress.credentials import ProxyCredentials
from hearth.egress.errors import EgressUnavailable
from hearth.engine.direct.client import DirectClient
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope
from tests.support.auth_proxy import PASSWORD, USERNAME, AuthProxy
from tests.support.local_product import LocalProductHandler, local_product_server

pytestmark = pytest.mark.slow


@pytest.fixture(autouse=True)
def synthetic_proxy_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async def load(reference: str) -> ProxyCredentials:
        assert reference == "keychain:hearth-synthetic-proxy"
        return ProxyCredentials(username=SecretStr(USERNAME), password=SecretStr(PASSWORD))

    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", load)


def proxy_settings(proxy: str) -> Settings:
    return Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True,
            default_min_interval_s=0,
            default_jitter_s=0,
        ),
        egress={"nord": {"proxy": proxy, "credentials": "keychain:hearth-synthetic-proxy"}},
        routing={"batch": "nord", "crawl": "nord", "eval": "nord"},
    )


@pytest.mark.parametrize("failure", ["authentication", "unreachable"])
async def test_unavailable_proxy_never_sends_to_origin(failure: str) -> None:
    with local_product_server() as origin:
        port = urlsplit(origin).port
        assert port is not None
        async with AuthProxy("http", (port,)) as upstream:
            upstream.reject_auth = True
            endpoint = upstream.url if failure == "authentication" else "http://127.0.0.1:1"
            gate = PolicyGate(proxy_settings(endpoint))
            before = len(LocalProductHandler.hits)
            async with DirectClient(gate) as client:
                with request_scope("crawl"), pytest.raises(EgressUnavailable, match="nord"):
                    await client.fetch(origin + "/notes.txt", timeout=5)
            assert len(LocalProductHandler.hits) == before
            assert not upstream.targets


async def test_direct_route_ignores_ambient_proxy_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    with local_product_server() as origin:
        gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
        async with DirectClient(gate) as client:
            response = await client.fetch(origin + "/notes.txt", timeout=3)
        assert response.status == 200
