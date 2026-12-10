"""W1 retailers from the Billions August 2026 audit, then a spec question and a price.

The blog https://billions.network/blog/us-retailers-ai-shopping-agents-audit links the sheet
whose CSV export is BILLIONS_CSV. Checked 2026-12-10: 51 retailer rows. Seven of those hosts
are in shops.toml (amazon, walmart, target, bestbuy, ebay, homedepot, newegg), so a live
draw that asks for ten inside the catalog stops with PoolError. The selector still requires
ten and ten.
"""

from __future__ import annotations

import csv
import io
import random
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from evals.capability.network import PoolError, Reject
from evals.capability.pools_index import Candidate

BILLIONS_CSV = (
    "https://docs.google.com/spreadsheets/d/"
    "1GGKIqoj-jqd2e-0SK9CdV3-rMO_pFsFbKj8CMHYNsSI/export?format=csv"
)
_SKIP = ("/cart", "/account", "/login", "/search", "/wishlist")
Fetch = Callable[[str], str]


@dataclass(frozen=True)
class Retailer:
    name: str
    host: str


@dataclass(frozen=True)
class SpecRow:
    label: str
    value: str


@dataclass(frozen=True)
class PageView:
    """What an ordinary signed-out window shows. The capture script fills this."""

    url: str
    title: str
    specs: tuple[SpecRow, ...]
    price: str | None
    currency: str | None
    text: str = ""
    needs_zip: bool = False
    needs_login: bool = False
    multi_variant: bool = False
    price_range: bool = False


@dataclass(frozen=True)
class ShopQuestion:
    label: str
    value: str
    question: str
    price_question: str
    price: str


def host_key(host: str) -> str:
    host = host.strip().lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def catalog_text() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / "src/hearth/config/connected_browser/shops.toml").read_text()


def shop_hosts(text: str) -> frozenset[str]:
    found: set[str] = set()
    _hosts(tomllib.loads(text), found)
    return frozenset(found)


def parse_retailers(text: str) -> tuple[Retailer, ...]:
    rows = list(csv.reader(io.StringIO(text)))
    header = next(
        (i for i, row in enumerate(rows) if row[:2] == ["Retailer", "Domain"]),
        None,
    )
    if header is None:
        raise PoolError("retailer sheet has no Retailer, Domain header")
    found: list[Retailer] = []
    for row in rows[header + 1 :]:
        if len(row) < 2 or "." not in row[1]:
            continue
        found.append(Retailer(row[0].strip(), host_key(row[1])))
    if not found:
        raise PoolError("retailer sheet listed no domains")
    return tuple(found)


def draw_retailers(
    retailers: tuple[Retailer, ...] | list[Retailer],
    known: frozenset[str],
    *,
    blocked: Callable[[str], bool],
    rng: random.Random,
    n: int = 10,
) -> tuple[Retailer, ...]:
    """Ten hosts that shops.toml names and ten that it does not. Denied hosts are out."""
    eligible = [item for item in retailers if not blocked(item.host)]
    inside = [item for item in eligible if item.host in known]
    outside = [item for item in eligible if item.host not in known]
    if len(inside) < n or len(outside) < n:
        raise PoolError(
            f"shop stratum short: {len(inside)} in shops.toml, "
            f"{len(outside)} outside, need {n} each"
        )
    rng.shuffle(inside)
    rng.shuffle(outside)
    return tuple(inside[:n] + outside[:n])


def product_urls(xml: str) -> list[str]:
    kept = [url for url in _locs(xml) if _product_page(url)]
    return sorted(set(kept))


def pick_pages(urls: list[str], rng: random.Random, n: int = 3) -> list[str]:
    if len(urls) < n:
        raise Reject("fewer than 3 product pages")
    return sorted(rng.sample(urls, n))


def choose(page: PageView, rng: random.Random) -> ShopQuestion:
    if page.needs_zip:
        raise Reject("page asks for a ZIP")
    if page.needs_login:
        raise Reject("page asks for a login")
    if page.multi_variant:
        raise Reject("multi-variant page")
    if page.price_range or _ranged(page.price):
        raise Reject("price range")
    if not page.price or not page.currency:
        raise Reject("no single price")
    eligible = [row for row in page.specs if _spec_ok(row, page)]
    if not eligible:
        raise Reject("no specification row outside the url and title")
    row = rng.choice(eligible)
    return ShopQuestion(
        label=row.label,
        value=row.value,
        question=f"What is the {row.label} of the item on this page?",
        price_question="What is the price shown for this item?",
        price=page.price,
    )


def shop_candidates(
    fetch: Fetch,
    sheet: str,
    catalog: str,
    blocked: Callable[[str], bool],
    rng: random.Random,
) -> Iterator[Candidate]:
    """Three product URLs from each drawn retailer's published sitemap."""
    drawn = draw_retailers(parse_retailers(sheet), shop_hosts(catalog), blocked=blocked, rng=rng)
    for retailer in drawn:
        urls = _retailer_pages(fetch, retailer.host)
        for url in pick_pages(urls, rng):
            yield Candidate(url, "page", retailer.name)


def _hosts(node: object, found: set[str]) -> None:
    if isinstance(node, dict):
        hosts = node.get("hosts")
        if isinstance(hosts, list):
            found.update(host_key(str(item)) for item in hosts)
        for value in node.values():
            _hosts(value, found)
    elif isinstance(node, list):
        for item in node:
            _hosts(item, found)


def _locs(xml: str) -> list[str]:
    try:
        root = fromstring(xml)
    except ParseError as exc:
        raise Reject("product sitemap is not XML") from exc
    return [
        (node.text or "").strip()
        for node in root.iter()
        if node.tag.rsplit("}", 1)[-1] == "loc" and node.text
    ]


def _product_page(url: str) -> bool:
    path = urlsplit(url).path.casefold()
    return bool(path) and not any(part in path for part in _SKIP)


def _spec_ok(row: SpecRow, page: PageView) -> bool:
    label = row.label.casefold()
    value = row.value.casefold()
    if not label or not value or label in {"price", "sale price"}:
        return False
    haystack = f"{page.url} {page.title}".casefold()
    return value not in haystack and label not in haystack


def _ranged(price: str | None) -> bool:
    if price is None:
        return False
    text = price.casefold()
    return " - " in text or text.startswith("from ") or " to " in text


def _retailer_pages(fetch: Fetch, host: str) -> list[str]:
    xml = fetch(f"https://{host}/sitemap.xml")
    pages = product_urls(xml)
    if pages:
        return pages
    children = [url for url in _locs(xml) if "product" in url.casefold()]
    gathered: list[str] = []
    for url in children:
        gathered.extend(product_urls(fetch(url)))
    if not gathered:
        raise Reject("no product sitemap")
    return sorted(set(gathered))
