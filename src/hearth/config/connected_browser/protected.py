"""User-selected exceptions to the curated protected-host rules."""

import ipaddress
import re
import socket
import tomllib
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator


@cache
def rules() -> tuple[frozenset[str], frozenset[str]]:
    data = tomllib.loads(Path(__file__).with_name("protected.toml").read_text(encoding="utf-8"))
    labels = frozenset(data.pop("portal_labels"))
    hosts = {host for group in data.values() for host in group}
    # An entry that names a product host (`www.dropbox.com`, `app.mercury.com`) is a service
    # whose cookies are scoped to the registrable domain: its other hosts (`paper.dropbox.com`,
    # `mercury.com`) hold the same session. Narrow account hosts such as `dashboard.stripe.com`
    # are left as listed: the rest of that domain is public.
    hosts |= {host.split(".", 1)[1] for host in hosts if host.startswith(("www.", "app."))}
    return frozenset(hosts), labels


_PRIVATE_SUFFIXES = (".local", ".localhost", ".localdomain", ".internal", ".home.arpa")


def private_network_host(host: str) -> bool:
    """Loopback, link-local, private, unique-local, shared and other non-public hosts.

    The user's browser resolves names and reaches the local network, so any-site mode (which
    reads whatever is not listed) would otherwise read `127.0.0.1` or an intranet page as the
    signed-in profile. Legacy IPv4 spellings (`2130706433`, `0x7f000001`, `0177.0.0.1`) are read
    the way a browser reads them.
    """
    # An IPv6 zone id (`fe80::1%25eth0`) names an interface, not another address.
    host = host.lower().rstrip(".").strip("[]").partition("%")[0]
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES):
        return True
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(host)
    except ValueError:
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return not address.is_global


def _matches(host: str, domains: frozenset[str] | tuple[str, ...]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


class AnySiteSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = Field(default=False, strict=True)
    protect_builtin: bool = Field(default=True, strict=True)
    also_protect: tuple[str, ...] = Field(default=(), max_length=500)
    allow_protected: tuple[str, ...] = Field(default=(), max_length=500)
    per_origin_per_hour: int = Field(default=30, ge=0, le=1000, strict=True)
    total_per_hour: int = Field(default=60, ge=0, le=1000, strict=True)

    @field_validator("also_protect", "allow_protected")
    @classmethod
    def hostnames(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        names = tuple(value.lower().removesuffix(".") for value in values)
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if any(
            len(name) > 253 or not re.fullmatch(rf"{label}(?:\.{label})*", name) for name in names
        ):
            raise ValueError("Use a hostname without a scheme, port, wildcard or path")
        return tuple(dict.fromkeys(names))

    def protected(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        if _matches(host, self.also_protect):
            return True
        # Opened only by an exact allow_protected entry, and not by turning the curated list off.
        if host in self.allow_protected:
            return False
        if private_network_host(host):
            return True
        if not self.protect_builtin:
            return False
        domains, labels = rules()
        return _matches(host, domains) or bool(labels.intersection(host.split(".")))

    def rule_count(self) -> int:
        domains, labels = rules() if self.protect_builtin else (frozenset(), frozenset())
        return len(domains.union(self.also_protect)) + len(labels)

    def resource_policy(self) -> dict[str, list[str] | bool]:
        """Named destinations the owned tab must check before loading a resource."""
        domains, labels = rules() if self.protect_builtin else (frozenset(), frozenset())
        # An exception is exact. An operator-protected domain always takes precedence.
        exceptions = [
            host for host in self.allow_protected if not _matches(host, self.also_protect)
        ]
        return {
            "domains": sorted(domains.union(self.also_protect, (s[1:] for s in _PRIVATE_SUFFIXES))),
            "labels": sorted(labels),
            "allow": exceptions,
            "per_site": not self.enabled,
        }
