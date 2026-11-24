"""Small, shared URL rules for links and the fetch boundary."""

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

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


def clean_url(value: str, base: str = "") -> str | None:
    value = value.strip()
    if not value:
        return None
    try:
        parts = urlsplit(urljoin(base, value))
        if parts.scheme not in {"http", "https", "mailto"} or (not parts.path and not parts.netloc):
            return None
        if parts.scheme != "mailto" and (not parts.hostname or parts.username or parts.password):
            return None
        # Drop only known tracking keys, preserving functional query parameters.
        query = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid", "mc_eid"}
        ]
        return urlunsplit(
            (parts.scheme, parts.netloc.lower(), parts.path, urlencode(query), parts.fragment)
        )
    except ValueError:
        return None


_HOME_PATHS = {"", "/", "/home", "/index", "/index.html", "/index.htm", "/index.php", "/home.html"}


def home_landing(requested: str, final: str) -> bool:
    start, end = urlsplit(requested), urlsplit(final)
    # A root query or hash can itself identify a document (including a client-side route).
    return bool(
        start.hostname
        and end.hostname
        and start.netloc.lower().removeprefix("www.") == end.netloc.lower().removeprefix("www.")
        and start.path.rstrip("/").lower() not in _HOME_PATHS
        and end.path.rstrip("/").lower() in _HOME_PATHS
        and (not end.query or not urlsplit(clean_url(final) or final).query)
        and not end.fragment
    )
