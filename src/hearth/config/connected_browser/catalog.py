"""Reviewed product and search routes. Configuration selects a packaged origin."""

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter

_SLOTS = {
    "{id}": r"(?P<id>[A-Z0-9-]{1,32})",
    "{sku}": r"(?P<sku>[0-9]{7,8})",
    "{slug}": r"(?P<slug>[a-zA-Z0-9][a-zA-Z0-9_-]*)",
    "{tag}": r"(?P<tag>[a-zA-Z0-9_-]+)",
}
_RESERVED = frozenset(
    (
        "account",
        "my-account",
        "your-account",
        "order",
        "orders",
        "your-orders",
        "cart",
        "basket",
        "checkout",
        "signin",
        "sign-in",
        "login",
        "logout",
    )
)


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    bare: str
    id: str
    aliases: tuple[str, ...] = ()
    selectors: tuple[str, ...] = ()
    suffix: str = ""


class SearchRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    path: str
    term: str
    page: str | None = None


class Layout(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    hosts: tuple[str, ...]
    routes: tuple[Route, ...]
    search: SearchRoute | None = None
    # Account widget markers withheld on connected-browser reads.
    identity: tuple[str, ...] = ()
    # Store and location widget markers: the own-place pass on every route (own_place.py).
    places: tuple[str, ...] = ()
    # Search and category paths beyond `search` for the own-place pass; never a grant.
    listings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProductPath:
    route: Route
    pattern: re.Pattern[str]
    identifier: re.Pattern[str]

    def target(self, path: str, query: str | None) -> str | None:
        match = self.pattern.fullmatch(path)
        if not match or not self.identifier.fullmatch(match["id"]):
            return None
        values = match.groupdict()
        if values.get("slug", "").lower() in _RESERVED:
            return None
        if query is not None:
            allowed = {selector.format_map(values) for selector in self.route.selectors}
            fields = query.split("&")
            if not allowed.issuperset(fields) or len({s.partition("=")[0] for s in fields}) != len(
                fields
            ):
                return None
        return self.route.bare.format_map(values)


def _compile(route: Route, template: str) -> ProductPath:
    # Escape every literal; even a broad catalog ID expression can only narrow its slot.
    pieces = re.split(r"({[a-z]+})", template)
    pattern = "".join(_SLOTS[p] if p.startswith("{") else re.escape(p) for p in pieces)
    return ProductPath(route, re.compile(pattern), re.compile(route.id))


@cache
def _layouts() -> dict[str, Layout]:
    data = tomllib.loads(Path(__file__).with_name("shops.toml").read_text(encoding="utf-8"))
    return TypeAdapter(dict[str, Layout]).validate_python(data)


def hold_layouts() -> None:
    """Keep this installation's shop layouts available across an in-place update."""
    _layouts()


@cache
def _origins() -> dict[str, str]:
    return {"https://" + host: name for name, layout in _layouts().items() for host in layout.hosts}


def shop_layout(origin: str) -> str | None:
    return _origins().get(origin)


def identity_markers(layout: str) -> tuple[str, ...]:
    return _layouts()[layout].identity


def place_markers(layout: str) -> tuple[str, ...]:
    return _layouts()[layout].places


@cache
def _paths(layout: str) -> tuple[ProductPath, ...]:
    return tuple(
        _compile(route, shape + ending)
        for route in _layouts()[layout].routes
        for shape in (route.bare, *route.aliases)
        for ending in (("", route.suffix) if route.suffix else ("",))
    )


def product_target(origin: str, layout: str, url: str) -> str | None:
    if len(url) > 8192 or not url.startswith(origin + "/") or "#" in url:
        return None
    path, sep, query = url[len(origin) :].partition("?")
    for rule in _paths(layout):
        if target := rule.target(path.removesuffix("/"), query if sep else None):
            return origin + target
    return None


def search_target(origin: str, layout: str, url: str) -> str | None:
    rule = _layouts()[layout].search
    if not rule or len(url) > 8192 or not url.startswith(origin + rule.path + "?") or "#" in url:
        return None
    query = url.partition("?")[2]
    # Reject duplicate/unknown keys and malformed escapes before rebuilding the only URL sent.
    if re.search(r"%(?![a-fA-F0-9]{2})", query):
        return None
    try:
        pairs = parse_qsl(
            query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=2
        )
    except ValueError:
        return None
    fields = dict(pairs)
    term = fields.get(rule.term, "")
    if (
        len(fields) != len(pairs)
        or fields.keys() - {rule.term, rule.page}
        or not term.strip()
        or len(term) > 256
        or not term.isprintable()
    ):
        return None
    canonical = {rule.term: term}
    if rule.page and rule.page in fields:
        page = fields[rule.page]
        if not re.fullmatch(r"[1-9][0-9]{0,3}", page):
            return None
        canonical[rule.page] = page
    return origin + rule.path + "?" + urlencode(canonical)


def public_shop(url: str) -> str | None:
    # Catalog layout for local extraction only. Connected authorization requires an exact origin.
    host = urlsplit(url).hostname or ""
    return shop_layout("https://www." + host.removeprefix("www."))


def public_product(url: str, layout: str) -> bool:
    path = urlsplit(url).path.rstrip("/")
    return any(rule.target(path, None) is not None for rule in _paths(layout))


def public_listing(url: str, layout: str) -> bool:
    # Classify a page already fetched. Public lists may have filters; this is never a grant.
    path = urlsplit(url).path.rstrip("/")
    search = _layouts()[layout].search
    if search and path == search.path:
        return True
    category = {"walmart": "/browse", "target": "/c"}.get(layout)
    return bool(category and (path == category or path.startswith(category + "/")))


def place_listing(url: str, layout: str) -> bool:
    # Scopes the own-place pass (engine/extract/place/own.py). It grants no access.
    path = urlsplit(url).path
    return any(
        path.startswith(entry) if entry.endswith("/") else path.rstrip("/") == entry
        for entry in _layouts()[layout].listings
    )
