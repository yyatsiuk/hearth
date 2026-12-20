"""Search results that are the same page, so that `evidence` reads each page once.

docs/DESIGN.md section 10, Evidence for a question. On the 48 site questions (2026-11-19),
11 of the 240 first-five slots went to a copy of another result: the same address with a
referral parameter (`?ref=devopscube.com`, `?trk=public_post_comment-text`,
`?source=post_page---`), a documentation page's Markdown twin (`dockerfile.md` beside
`dockerfile/`), or an address that redirects to another result. The first two are seen in
the addresses; a redirect only when the page is read (read_set.py).

The rule is conservative: two addresses are one page only when they differ in nothing that
can select what a server shows. Parameters are dropped only when their name is a campaign
or click identifier, or their value names a referrer; every other parameter is kept, so
`?in=vault/policies` (a tutorial's collection) and `?amp=` stay distinct. The parameters
are compared as written: a server reads the bytes it is sent, so `q=East%20Bay`, `q=East+Bay`
and `q=%E9` are three pages. A fragment naming a client-side route (`#/north`) selects what the
page's script draws and stays; a plain anchor (`#overview`) does not.
"""

import re
from collections.abc import Sequence
from urllib.parse import unquote_plus, urlsplit

from hearth.models import SearchResult
from hearth.text.urls import route_fragment

# Analytics campaign tags (utm_*) and click identifiers of ad, mail and social platforms:
# set by whoever links to the page, read only by trackers.
_CLICK_IDS = frozenset(
    {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "trk", "ref_src"}
)
# `ref` also names a branch or tag on code hosts and their APIs, so it counts only when its
# value is shaped like a referring host name (`ref=devopscube.com`, `ref=victoria.dev`).
_REFERRER = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,6}")
# A directory's index page, and a documentation page's Markdown source served beside it.
_TWIN = re.compile(r"/index\.(?:html?|md)$|\.md$")


def _referral(key: str, value: str) -> bool:
    key = key.lower()
    if key.startswith("utm_") or key in _CLICK_IDS:
        return True
    if key == "ref":
        return _REFERRER.fullmatch(value.lower()) is not None
    # Medium marks every outbound link with `source=post_page---...`.
    return key == "source" and value.startswith("post_page")


def _field(part: str) -> tuple[str, str]:
    """A query field's name and value as the page that wrote it meant them, for `_referral`."""
    key, _, value = part.partition("=")
    return unquote_plus(key), unquote_plus(value)


def content_fields(query: str) -> tuple[str, ...]:
    """The fields of a raw query that can select what a server shows, as written, in text order.

    Only campaign and click identifiers and a referrer's name are left out: any other field
    (`year=2024`, `lid=1`) may choose the page, so an address with it is not a copy of one
    without it.
    """
    return tuple(sorted(part for part in query.split("&") if part and not _referral(*_field(part))))


def page_key(url: str) -> tuple[str, str, str]:
    """What identifies the page an address shows; equal keys are copies of one page.

    The scheme, a plain anchor, a trailing slash and the parameters above are left out, and
    `page.md`, `page/index.md` and `page/index.html` are `page`. `page.html` stays itself:
    beside a `page/` directory it can be another page. The last part is the other parameters,
    in text order (`content_fields`), and a client-side route after `#`.
    """
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower().rstrip(".")
        # A non-default port can serve a different site on the same hostname.
        if parts.port is not None and (parts.scheme, parts.port) not in {
            ("https", 443),
            ("http", 80),
        }:
            host = f"[{host}]:{parts.port}" if ":" in host else f"{host}:{parts.port}"
    except ValueError:
        return url, "", ""  # not a valid address: only itself
    path = _TWIN.sub("", parts.path)
    route = route_fragment(parts.fragment)
    query = "&".join(content_fields(parts.query)) + (f"#{route}" if route else "")
    return host, path.rstrip("/") or "/", query


def collapse(results: Sequence[SearchResult]) -> tuple[SearchResult, ...]:
    """The results with every later copy of an earlier one left out."""
    seen: set[tuple[str, str, str]] = set()
    kept = []
    for result in results:
        key = page_key(result.url)
        if key not in seen:
            seen.add(key)
            kept.append(result)
    return tuple(kept)
