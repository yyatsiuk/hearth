"""Small, shared URL rules for links and the fetch boundary."""

from collections.abc import Callable
from functools import cache
from urllib.parse import urljoin, urlsplit, urlunsplit

from hearth.text.urls import without_tracking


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
        # Drop only known tracking components of the query as written: the server is sent the
        # same bytes the page linked, so `%20` stays `%20` and an invalid `%E9` stays `%E9`.
        return urlunsplit(
            (
                parts.scheme,
                parts.netloc.lower(),
                parts.path,
                without_tracking(parts.query),
                parts.fragment,
            )
        )
    except ValueError:
        return None


def link_cleaner() -> Callable[[str, str], str | None]:
    """`clean_url` that remembers its answers for as long as the caller keeps it.

    For one reading of one page, which cleans the same links several times over. The answer
    depends only on the two strings, and each caller owns its memory: it goes with the caller.
    """
    return cache(clean_url)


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
