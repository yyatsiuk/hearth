"""Small, shared URL rules for links and the fetch boundary."""

from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit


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
