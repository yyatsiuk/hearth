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
`?in=vault/policies` (a tutorial's collection) and `?amp=` stay distinct.
"""

import re
from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit

from hearth.models import SearchResult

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


def page_key(url: str) -> tuple[str, str, str]:
    """What identifies the page an address shows; equal keys are copies of one page.

    The scheme, the fragment, a trailing slash and the parameters above are left out, and
    `page.md`, `page/index.md` and `page/index.html` are `page`. `page.html` stays itself:
    beside a `page/` directory it can be another page.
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
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not _referral(key, value)
    )
    return host, path.rstrip("/") or "/", urlencode(query)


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
