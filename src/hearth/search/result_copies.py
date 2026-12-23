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

That is a judgement about addresses, and a copy is read by no one, so it holds only for
results a search listed. A page the caller named, or a read begun before the final order,
is matched by `request_key`: the same thing asked of a server, nothing more. And a result
left out as a copy is named in the reply (`collapse_noted`), so that a twin the rule got
wrong can be read.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote_plus, urlsplit

from hearth.models import SearchResult
from hearth.reply_memo import per_reply
from hearth.text.urls import normalize_url, route_fragment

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


def _ordered_values(query: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The values of each parameter written more than once, in the order written.

    `?stop=Reno&stop=Boise` is a list, and a server reads it in order: a route from Reno, then
    Boise. The fields of different names have no order (`page_key` sorts them).
    """
    values: dict[str, list[str]] = {}
    for key, value in parse_qsl(query, keep_blank_values=True):
        if not _referral(key, value):
            values.setdefault(key, []).append(value)
    return tuple(sorted((key, tuple(found)) for key, found in values.items() if len(found) > 1))


def _file_beside_its_markdown(path: str) -> bool:
    """`fare.txt.md`: a Markdown rendering is `page.md` beside `page`, so a name that already
    has an extension before `.md` is a file of its own, not the twin of `fare.txt`."""
    stem = path.removesuffix(".md")
    return stem != path and "." in stem.rsplit("/", 1)[-1]


def copy_key(url: str) -> tuple[str, str, str, tuple[object, ...]]:
    """`page_key` and what that key leaves out although a server reads it.

    Equal keys are probable copies of one page: results to leave out of a listing, never
    addresses to read as one another (`request_key`).
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return (*page_key(url), ())
    return (*page_key(url), (_ordered_values(parts.query), _file_beside_its_markdown(parts.path)))


@per_reply
def request_key(url: str) -> str:
    """The request an address makes; equal keys ask a server for the same thing.

    Only what a server or a reader cannot tell apart is left out: the case of the scheme and
    host, a default port, tracking parameters and an empty fragment. The path, every other
    parameter in the order written, the scheme and any fragment stay, since each can select
    what is shown (`copy_key` answers a different question: whether a listing repeats itself).
    """
    text = url.strip()
    try:
        fragment = urlsplit(text).fragment
        base = normalize_url(text)
    except ValueError:
        return text  # not a request it can read: only itself
    return f"{base}#{fragment}" if fragment else base


@dataclass(frozen=True, slots=True)
class LeftOut:
    """An address left out as a copy of the one at `of`, which stays and is read."""

    url: str
    of: str


def collapse_noted(
    results: Sequence[SearchResult],
) -> tuple[tuple[SearchResult, ...], tuple[LeftOut, ...]]:
    """The results with every later copy of an earlier one left out, and the copies named.

    A copy that asks for the same thing as the result it copies is not named: nothing was
    left out but a tracking tag.
    """
    seen: dict[tuple[object, ...], SearchResult] = {}
    kept: list[SearchResult] = []
    left: list[LeftOut] = []
    for result in results:
        key = copy_key(result.url)
        if (first := seen.get(key)) is None:
            seen[key] = result
            kept.append(result)
        elif request_key(result.url) != request_key(first.url):
            left.append(LeftOut(result.url, first.url))
    return tuple(kept), tuple(left)


def collapse(results: Sequence[SearchResult]) -> tuple[SearchResult, ...]:
    """The results with every later copy of an earlier one left out."""
    return collapse_noted(results)[0]
