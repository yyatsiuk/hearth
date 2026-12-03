"""Resolve a fixed route only after its target passes host policy."""

import asyncio
import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

from hearth.egress.credentials import ProxyCredentials, load_proxy_credentials
from hearth.egress.errors import EgressUnavailable
from hearth.policy.gate import PolicyGate, resolve_host
from hearth.ports import Gatekeeper
from hearth.request_context import Job, current_job, request_scope
from hearth.text.urls import normalize_url

__all__ = [
    "ResolvedRoute",
    "load_proxy_credentials",
    "resolve_route",
    "resolve_target",
    "selected_route_name",
]


@dataclass(frozen=True)
class ResolvedRoute:
    name: str
    proxy: str | None = None
    credentials: ProxyCredentials | None = None
    proxy_addresses: tuple[str, ...] = ()
    identity: str = ""


async def resolve_route(gate: Gatekeeper, url: str, job: Job | None = None) -> ResolvedRoute:
    name = await selected_route_name(gate, url, job)
    identity = _identity(gate)
    if name == "direct":
        return ResolvedRoute(name, identity=identity)
    # Lightweight gate doubles only support direct, checked above.
    assert isinstance(gate, PolicyGate)
    configured = gate.settings.egress[name]
    try:
        credentials = (
            await load_proxy_credentials(configured.credentials) if configured.credentials else None
        )
        if configured.credentials and credentials is None:
            raise EgressUnavailable(name)
        host = urlsplit(configured.proxy).hostname
        assert host is not None
        addresses = await _addresses(gate, host)
        if not addresses or any(
            ipaddress.ip_address(address).is_unspecified
            or ipaddress.ip_address(address).is_multicast
            for address in addresses
        ):
            raise EgressUnavailable(name)
    except (OSError, ValueError, TimeoutError):
        raise EgressUnavailable(name) from None
    if await selected_route_name(gate, url, job) != name or _identity(gate) != identity:
        raise EgressUnavailable(name)
    return ResolvedRoute(name, configured.proxy, credentials, addresses, identity)


async def selected_route_name(gate: Gatekeeper, url: str, job: Job | None = None) -> str:
    with request_scope(job or current_job.get()):
        admission = await gate.allows(url)
    if not admission.allowed:
        raise PermissionError(admission.reason or "Target denied by policy")
    name = admission.egress
    if name != "direct" and (not isinstance(gate, PolicyGate) or name not in gate.settings.egress):
        raise EgressUnavailable(name)
    return name


async def resolve_target(gate: Gatekeeper, url: str) -> tuple[str, ...]:
    admission = await gate.allows(url)
    if not admission.allowed:
        raise PermissionError(admission.reason or "Target denied by policy")
    try:
        host = urlsplit(normalize_url(url)).hostname
        assert host is not None
        addresses = await _addresses(gate, host)
    except (OSError, ValueError, TimeoutError):
        raise PermissionError("Target address resolution unavailable") from None
    admission = await gate.allows(url)
    if (
        not admission.allowed
        or not addresses
        or not all(gate.address_allowed(address) for address in addresses)
    ):
        raise PermissionError(admission.reason or "Private or non-public network address refused")
    return addresses


def _identity(gate: Gatekeeper) -> str:
    return gate.settings.policy_hash if isinstance(gate, PolicyGate) else "direct"


async def _addresses(gate: Gatekeeper, host: str) -> tuple[str, ...]:
    try:
        return (str(ipaddress.ip_address(host)),)
    except ValueError:
        resolver = gate._resolver if isinstance(gate, PolicyGate) else resolve_host
        async with asyncio.timeout(5):
            answers = await resolver(host)
        return tuple(dict.fromkeys(str(ipaddress.ip_address(address)) for address in answers))
