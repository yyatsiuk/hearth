"""Exact origin grants with a conservative browser-compatible URL boundary."""

import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit

from hearth.text.urls import normalize_url

_UNSAFE_PORTS = {
    1719,
    1720,
    1723,
    2049,
    3659,
    4045,
    5060,
    5061,
    6000,
    6566,
    6665,
    6666,
    6667,
    6668,
    6669,
    6697,
    10080,
}
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def _ascii_host_url(value: str) -> str:
    import httpx  # noqa: PLC0415 - only when validating a connected URL

    if any(ord(char) < 32 or ord(char) == 127 for char in value) or "\\" in value:
        raise ValueError
    original = urlsplit(value)
    if (
        original.scheme.lower() not in {"http", "https"}
        or original.hostname is None
        or original.hostname.endswith("..")
        or original.username is not None
        or original.password is not None
    ):
        raise ValueError
    # IDNA 2008 preserves sharp-s/final-sigma identity; the policy codec would map them.
    host = httpx.URL(value).raw_host.decode("ascii")
    authority = f"[{host}]" if ":" in host else host
    if original.port is not None:
        authority += f":{original.port}"
    return urlunsplit(
        (original.scheme, authority, original.path, original.query, original.fragment)
    )


def normalize_connected_url(value: str) -> str:
    """Normalize an absolute read URL, retaining meaningful path/query bytes."""
    import httpx  # noqa: PLC0415 - keep settings discovery transport-free

    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 8192:
            raise ValueError
        browser_url = urlsplit(str(httpx.URL(_ascii_host_url(value))))
        normalized = normalize_url(urlunsplit(browser_url))
        parsed = urlsplit(normalized)
        host = parsed.hostname or ""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.split(".")
            if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in labels):
                raise ValueError from None
            # WHATWG treats numeric-ending hosts as IPv4, unlike Python's URL parser.
            if labels[-1].isdigit() or labels[-1].startswith("0x"):
                raise ValueError from None
            # Machine policy currently uses IDNA 2003. Refuse browser names whose
            # IDNA-2008 identity would evade a rule stored under a different host.
            unicode_host = ".".join(
                label[4:].encode("ascii").decode("punycode") if label.startswith("xn--") else label
                for label in labels
            )
            if unicode_host.encode("idna").decode("ascii") != host:
                raise ValueError from None
        port = parsed.port
        if port is not None and ((port < 1024 and port not in {80, 443}) or port in _UNSAFE_PORTS):
            raise ValueError
        # A fragment can be the entire route of a signed-in SPA. Tracking-shaped
        # query fields can also be meaningful; only canonicalize the authority.
        return urlunsplit(
            (
                parsed.scheme,
                parsed.netloc,
                browser_url.path or "/",
                browser_url.query,
                browser_url.fragment,
            )
        )
    except (ValueError, UnicodeError, httpx.InvalidURL):
        raise ValueError("invalid_connected_url") from None


def normalize_origin(value: str) -> str:
    """Add-site input defaults to HTTPS; authorization compares this exact result."""
    if not isinstance(value, str):
        raise ValueError("invalid_connected_url")
    url = value if "://" in value else f"https://{value}"
    parsed = urlsplit(normalize_connected_url(url))
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
