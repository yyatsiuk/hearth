"""Reviewed product document paths. Configuration can select only a packaged origin."""

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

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


class Layout(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    hosts: tuple[str, ...]
    routes: tuple[Route, ...]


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


@cache
def _origins() -> dict[str, str]:
    return {"https://" + host: name for name, layout in _layouts().items() for host in layout.hosts}


def shop_layout(origin: str) -> str | None:
    return _origins().get(origin)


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
