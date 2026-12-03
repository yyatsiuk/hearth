"""A host name that does not resolve: what to try instead (docs/DESIGN.md section 5).

On 2026-11-26 `www.lni.wa.gov` failed to resolve twice while `lni.wa.gov` read. hearth does
not ask another host by itself, which would be a different site to the policy; the next step
names the same address without (or with) `www.` as worth one try.
"""

import ipaddress
from urllib.parse import urlsplit, urlunsplit


def sibling_address(url: str) -> str | None:
    """The same address with `www.` removed or added; None for an address or a bare name."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or parts.username or parts.password or _address(host):
        return None
    if host.startswith("www."):
        sibling = host.removeprefix("www.")
        if "." not in sibling:
            return None
    elif "." in host:
        sibling = "www." + host
    else:
        return None
    netloc = sibling if port is None else f"{sibling}:{port}"
    return urlunsplit(parts._replace(netloc=netloc))


def unresolved_step(url: str) -> str:
    """The next step of a read whose host name did not resolve."""
    host = urlsplit(url).hostname or url
    step = f"The name {host} did not resolve; check the address."
    if (sibling := sibling_address(url)) is None:
        return step
    way = "without" if host.startswith("www.") else "with"
    return f"{step} The same address {way} www., `{sibling}`, is worth one try."


def _address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
