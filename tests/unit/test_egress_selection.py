"""Targets are admitted before credentials, proxy DNS, and fixed-route selection."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from hearth.config import HostPolicy, Settings
from hearth.egress import selection
from hearth.egress.credentials import ProxyCredentials
from hearth.egress.errors import EgressUnavailable
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission
from hearth.request_context import current_job


async def public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


def configured(*, credentials: str | None = None) -> Settings:
    return Settings(
        egress={"fixed": {"proxy": "socks5://127.0.0.1:1080", "credentials": credentials}},
        routing={"crawl": "fixed"},
    )


async def test_explicit_job_selects_proxy_without_relaxing_target_policy() -> None:
    gate = PolicyGate(configured(), resolver=public_dns)
    route = await selection.resolve_route(gate, "https://example-forum.com/", "crawl")
    assert route.name == "fixed" and route.proxy == "socks5://127.0.0.1:1080"
    assert route.proxy_addresses == ("127.0.0.1",)
    assert route.identity == gate.settings.policy_hash
    assert current_job.get() == "scrape"
    with pytest.raises(PermissionError):
        await selection.resolve_route(gate, "http://10.0.0.1/", "crawl")


async def test_denied_target_never_loads_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async def forbidden(reference: str):
        raise AssertionError("Denied target reached credential lookup")

    monkeypatch.setattr(selection, "load_proxy_credentials", forbidden)
    gate = PolicyGate(
        configured(credentials="keychain:synthetic").model_copy(
            update={"policy": (HostPolicy(host="example-forum.com", deny=True),)}
        ),
        resolver=public_dns,
    )
    with pytest.raises(PermissionError):
        await selection.resolve_route(gate, "https://example-forum.com/", "crawl")


async def test_unknown_route_is_rejected_without_loading_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def forbidden(reference: str):
        raise AssertionError("Route-only lookup reached credentials")

    monkeypatch.setattr(selection, "load_proxy_credentials", forbidden)
    gate = PolicyGate(Settings(routing={"crawl": "missing"}), resolver=public_dns)
    with pytest.raises(EgressUnavailable, match="missing"):
        await selection.selected_route_name(gate, "https://example-forum.com/", "crawl")
    with pytest.raises(EgressUnavailable, match="missing"):
        await selection.resolve_route(gate, "https://example-forum.com/", "crawl")


async def test_route_name_does_not_access_secrets_but_full_resolution_requires_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked_up = []

    async def missing(reference: str):
        looked_up.append(reference)
        return None

    monkeypatch.setattr(selection, "load_proxy_credentials", missing)
    gate = PolicyGate(configured(credentials="keychain:synthetic"), resolver=public_dns)
    assert (
        await selection.selected_route_name(gate, "https://example-forum.com/", "crawl") == "fixed"
    )
    assert not looked_up
    with pytest.raises(EgressUnavailable, match="fixed"):
        await selection.resolve_route(gate, "https://example-forum.com/", "crawl")
    assert looked_up == ["keychain:synthetic"]


async def test_route_resolution_returns_redacted_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def loaded(reference: str):
        return ProxyCredentials(
            username=SecretStr("synthetic-user"), password=SecretStr("synthetic-pass")
        )

    monkeypatch.setattr(selection, "load_proxy_credentials", loaded)
    gate = PolicyGate(configured(credentials="keychain:synthetic"), resolver=public_dns)
    route = await selection.resolve_route(gate, "https://example-forum.com/", "crawl")
    assert route.credentials is not None
    assert route.credentials.username.get_secret_value() == "synthetic-user"
    assert "synthetic-user" not in repr(route) and "synthetic-pass" not in repr(route)


async def test_target_resolution_checks_the_addresses_it_returns() -> None:
    answers = iter([("93.184.216.34",), ("10.0.0.1",), ("93.184.216.34",)])

    async def rebinding(host: str) -> tuple[str, ...]:
        return next(answers)

    gate = PolicyGate(Settings(), resolver=rebinding)
    with pytest.raises(PermissionError):
        await selection.resolve_target(gate, "https://example-forum.com/")


async def test_target_resolution_returns_admitted_ips() -> None:
    gate = PolicyGate(Settings(), resolver=public_dns)
    assert await selection.resolve_target(gate, "https://example-forum.com/") == ("93.184.216.34",)


async def test_policy_change_during_credential_lookup_refuses_stale_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = tmp_path / "machine-policy.toml"

    async def changing(reference: str):
        policy.write_text(
            '[[policy]]\nhost="example-forum.com"\negress="direct"\n', encoding="utf-8"
        )
        return ProxyCredentials(
            username=SecretStr("synthetic-user"), password=SecretStr("synthetic-pass")
        )

    monkeypatch.setattr(selection, "load_proxy_credentials", changing)
    gate = PolicyGate(configured(credentials="keychain:synthetic"), resolver=public_dns)
    with pytest.raises(EgressUnavailable):
        await selection.resolve_route(gate, "https://example-forum.com/", "crawl")


async def test_gatekeeper_double_supports_only_direct() -> None:
    class Gate:
        async def allows(self, url: str) -> Admission:
            return Admission(allowed=True)

    route = await selection.resolve_route(Gate(), "https://example-forum.com/")
    assert route.name == "direct" and route.proxy is None
