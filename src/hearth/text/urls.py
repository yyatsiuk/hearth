"""Infer schemes for user-entered addresses and canonicalize HTTP URLs."""

import ipaddress
import re
from contextlib import suppress
from urllib.parse import unquote_plus, urlsplit, urlunsplit

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.I)
_BARE_HOST = re.compile(rf"(?:{_LABEL}(?:\.{_LABEL})+\.?|\[[a-f0-9:.]+\])(?::[0-9]+)?", re.I)
_IPV4 = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}")


def with_https(value: str) -> str:
    """Infer HTTPS at user entry points. The normal URL and host checks still apply."""
    # A colon after a scheme name is explicit, even for a scheme containing a dot.
    if _SCHEME.match(value):
        return value
    authority, slash, _ = value.partition("/")
    # A bare dotted name is as likely a file as a host (notes.md, main.py, archive.zip are all
    # registrable domains), so only an address that also carries a path is taken for one.
    if not slash or any(ord(char) < 32 or ord(char) == 127 or char == "\\" for char in value):
        return value
    try:
        ascii_authority = authority.encode("idna").decode("ascii")
    except UnicodeError:
        return value
    if not _BARE_HOST.fullmatch(ascii_authority):
        return value
    host = ascii_authority.rsplit(":", 1)[0] if not ascii_authority.startswith("[") else ""
    last = host.rstrip(".").rsplit(".", 1)[-1]
    # A version or section directory (v1.2/notes) ends in digits; a host name does not,
    # unless the whole of it is an IP address, which the address guard then judges.
    if host and not (last.isalpha() or last.startswith("xn--") or _IPV4.fullmatch(host)):
        return value
    return "https://" + value


def log_host(host: str) -> str:
    """A bare DNS or IP literal suitable for a diagnostic, including from a stored record."""
    if "%" in host:
        return ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            ascii_host = host.rstrip(".").encode("idna").decode("ascii").lower()
        except UnicodeError:
            return ""
        # DNS service labels may contain underscores; bare-address inference stays stricter.
        if not re.fullmatch(rf"{_LABEL}(?:\.{_LABEL})*", ascii_host.replace("_", "a")):
            return ""
    return host


def log_url_host(url: str) -> str:
    try:
        return log_host(urlsplit(normalize_url(url)).hostname or "")
    except ValueError:
        return ""


def normalize_url(url: str, *, keep_query: bool = False) -> str:
    """Canonicalise HTTP URLs without reordering or re-encoding meaningful queries."""
    if any(ord(char) < 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise ValueError("URL contains control characters or a backslash")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only absolute http and https URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs with credentials are not allowed")
    host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    # DNS names retain their IDNA form; IP rules use canonical literals.
    with suppress(ValueError):
        host = str(ipaddress.ip_address(host))
    if "%" in host or any(c.isspace() for c in host):
        raise ValueError("Invalid host")
    authority = f"[{host}]" if ":" in host else host
    port = parsed.port
    if port is not None and (parsed.scheme.lower(), port) not in (("http", 80), ("https", 443)):
        authority += f":{port}"
    # Tracking fields identify visitors, not page content; preserve other query bytes.
    query = (
        parsed.query
        if keep_query
        else "&".join(part for part in parsed.query.split("&") if part and not _tracking(part))
    )
    return urlunsplit((parsed.scheme.lower(), authority, parsed.path or "/", query, ""))


def _tracking(part: str) -> bool:
    key = unquote_plus(part.split("=", 1)[0]).lower()
    return key.startswith("utm_") or key in {"fbclid", "gclid", "mc_cid", "mc_eid"}
