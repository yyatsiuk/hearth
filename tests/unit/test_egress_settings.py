"""Routing configuration is validated and participates in daemon identity."""

import pytest

from hearth.config import Settings


def test_routing_and_proxy_configuration_change_policy_identity() -> None:
    direct = Settings()
    first = Settings(
        egress={"fixed": {"proxy": "socks5://proxy.example-forum.com:1080"}},
        routing={"crawl": "fixed"},
    )
    changed = Settings(
        egress={"fixed": {"proxy": "https://proxy.example-forum.com:443"}},
        routing={"crawl": "fixed"},
    )
    assert len({direct.policy_hash, first.policy_hash, changed.policy_hash}) == 3


@pytest.mark.parametrize(
    "proxy",
    [
        "ftp://proxy.example-forum.com:21",
        "https://synthetic-user:synthetic-password@proxy.example-forum.com:443",
        "http://proxy.example-forum.com/path",
        "http://proxy.example-forum.com?secret=synthetic",
        "http://proxy.example-forum.com#fragment",
        "http://proxy.example-forum.com:0",
        "http://proxy.example-forum.com\\evil",
        "http://proxy.example-forum.com\n",
    ],
)
def test_invalid_or_credential_bearing_proxy_urls_are_rejected(proxy: str) -> None:
    with pytest.raises(ValueError):
        Settings(egress={"fixed": {"proxy": proxy}})


def test_direct_route_cannot_be_redefined() -> None:
    with pytest.raises(ValueError):
        Settings(egress={"direct": {"proxy": "http://127.0.0.1:8080"}})


@pytest.mark.parametrize("reference", ["env:SECRET", "keychain:", "keychain:bad\nservice"])
def test_proxy_credentials_require_a_valid_keychain_reference(reference: str) -> None:
    with pytest.raises(ValueError):
        Settings(egress={"fixed": {"proxy": "http://127.0.0.1:8080", "credentials": reference}})
