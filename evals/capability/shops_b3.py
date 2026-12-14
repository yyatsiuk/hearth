"""W1 retailers from the Billions August 2026 audit, then a spec question and a price.

The blog https://billions.network/blog/us-retailers-ai-shopping-agents-audit links the sheet
whose CSV export is BILLIONS_CSV. Checked 2026-12-10: 51 retailer rows. Seven of those hosts
are in shops.toml. The catalog stratum keeps every one that survives machine policy, and the
other stratum fills 20 minus that count.
"""

from __future__ import annotations

import contextlib
import csv
import gzip
import io
import random
import re
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from evals.capability.network import DownloadFailed, PoolError, QuotaError, Reject
from evals.capability.pools_index import Candidate

BILLIONS_CSV = (
    "https://docs.google.com/spreadsheets/d/"
    "1GGKIqoj-jqd2e-0SK9CdV3-rMO_pFsFbKj8CMHYNsSI/export?format=csv"
)
_SKIP = ("/cart", "/account", "/login", "/search", "/wishlist")
# Path parts and query keys that mark a product page on common retail sites. A home page
# link without one is a store locator, a browse page or a promotion (pilot 2026-12-11).
_PRODUCT_PARTS = (
    "/p/",
    "/pd/",
    "/ip/",
    "/dp/",
    "/product/",
    "/products/",
    "/prod/",
    "/item/",
    "/itm/",
    "/sku/",
)
_PRODUCT_KEYS = frozenset({"skuid", "sku", "pid", "productid"})
_HUB_PARTS = (
    "/b/",
    "/c/",
    "/category",
    "/categories",
    "/collections",
    "/browse",
    "/department",
    "/shop/",
)
_HUBS = 3
# Sitemap paths that are not single products: store locators, browse, brand and content pages.
# Home Depot's sitemaps list store-locator (/l/) and browse (/b/) pages beside products
# (overnight pilot, 2026-12-11).
_NOT_PRODUCT_PARTS = (
    "/l/",
    "/store/",
    "/stores/",
    "/locations/",
    "/b/",
    "/c/",
    "/category",
    "/categories",
    "/brand/",
    "/brands/",
    "/collection/",
    "/collections/",
    "/pages/",
    "/blog",
    "/help",
    "/services/",
)
Fetch = Callable[[str], str]


@dataclass(frozen=True)
class Retailer:
    name: str
    host: str


@dataclass(frozen=True)
class ShopDraw:
    retailers: tuple[Retailer, ...]
    catalog: int
    other: int
    reserves: tuple[Retailer, ...]


@dataclass(frozen=True)
class ShopRun:
    """Mutable kept-count shared with the draw, plus the category fallback."""

    category: Callable[[str], list[str]] | None = None
    kept: dict[str, int] | None = None
    report: dict[str, int] | None = None
    # Pages per retailer: 3 fills the full plan's 60 from 20 retailers; a smaller plan takes 1.
    per_retailer: int = 3
    # Candidate pages tried per retailer before the next retailer; None reads all of them.
    tries_per_retailer: int | None = None
    # Per-retailer caps that differ, keyed by host without "www.": a resumed draw keeps the cap
    # its journal was drawn under for the retailers it already tried.
    tries_by_host: Mapping[str, int] = field(default_factory=dict)
    # Full W1 (2026-12-13): a retailer with no kept page after this many tries is left. Every
    # retailer that gave a question gave its first on try 1 or 2; 16 of 20 gave none in 12.
    early_leave: int | None = None
    # Candidates the journal already holds. A retailer whose first page comes at or after this
    # count is new and takes early_leave; earlier ones replay under the rule they were drawn by.
    early_after: int = 0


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
    links: tuple[str, ...] = ()
    visitor_check: bool = False


@dataclass(frozen=True)
class ShopQuestion:
    label: str
    value: str
    question: str
    price_question: str
    price: str
    price_available: bool = True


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
) -> ShopDraw:
    """Keep the original 20 and use the rest of the seeded shuffle as reserves."""
    eligible = [item for item in retailers if not blocked(item.host)]
    inside = [item for item in eligible if item.host in known]
    outside = [item for item in eligible if item.host not in known]
    catalog = min(len(inside), 20)
    other = 20 - catalog
    if len(outside) < other:
        raise PoolError(
            f"shop stratum short: {len(inside)} in shops.toml, "
            f"{len(outside)} outside, need {catalog} and {other}"
        )
    rng.shuffle(inside)
    rng.shuffle(outside)
    return ShopDraw(
        tuple(inside[:catalog] + outside[:other]),
        catalog,
        other,
        tuple(inside[catalog:] + outside[other:]),
    )


def product_urls(xml: str) -> list[str]:
    """Pages in a urlset. A sitemap index's children are sitemaps, not pages."""
    if _root(xml) == "sitemapindex":
        return []
    kept = [url for url in _locs(xml) if _product_page(url)]
    return sorted(set(kept))


def child_sitemaps(xml: str) -> list[str]:
    if _root(xml) != "sitemapindex":
        return []
    return [url for url in _locs(xml) if url]


def robots_sitemaps(text: str) -> list[str]:
    found: list[str] = []
    for line in text.splitlines():
        name, _, value = line.partition(":")
        if name.strip().lower() == "sitemap" and value.strip():
            found.append(value.strip())
    return found


def decode_sitemap(body: bytes) -> str:
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    return body.decode()


def choose(page: PageView, rng: random.Random, *, label: str | None = None) -> ShopQuestion:
    if page.needs_zip:
        raise Reject("page asks for a ZIP")
    if page.needs_login:
        raise Reject("page asks for a login")
    if page.multi_variant:
        raise Reject("multi-variant page")
    if page.price_range or _ranged(page.price):
        raise Reject("price range")
    priced = bool(page.price and page.currency)
    if label is None:
        eligible = [row for row in page.specs if _spec_ok(row, page)]
        if not eligible:
            raise Reject("no specification row outside the url and title")
        label = rng.choice(eligible).label
    matches = [row for row in page.specs if row.label == label]
    if len(matches) != 1:
        raise Reject("specification label missing or ambiguous")
    row = matches[0]
    return ShopQuestion(
        label=row.label,
        value=row.value,
        question=f"What is the {row.label} of the item on this page?",
        price_question="What is the price shown for this item?",
        price=page.price or "",
        price_available=priced,
    )


def shop_candidates(
    fetch: Fetch,
    sheet: str,
    catalog: str,
    blocked: Callable[[str], bool],
    rng: random.Random,
    run: ShopRun | None = None,
) -> Iterator[Candidate]:
    """Product URLs for each drawn retailer. A reject of one page draws the next."""
    options = run or ShopRun()
    known = shop_hosts(catalog)
    drawn = draw_retailers(parse_retailers(sheet), known, blocked=blocked, rng=rng)
    if options.report is not None:
        options.report["catalog"] = drawn.catalog
        options.report["other"] = drawn.other
    state = options.kept if options.kept is not None else {"n": 0}
    reserves = iter(drawn.reserves)
    yielded = 0
    for primary in drawn.retailers:
        # Already kept products stand. A reserve fills only this retailer's remaining slots.
        target = state["n"] + options.per_retailer
        for retailer in chain((primary,), reserves):
            try:
                urls = retailer_pages(fetch, retailer.host, options.category)
            except Reject:
                urls = []
            rng.shuffle(urls)
            cap = options.tries_by_host.get(
                retailer.host.removeprefix("www."), options.tries_per_retailer
            )
            early = options.early_leave if yielded >= options.early_after else None
            start = state["n"]
            for tried, url in enumerate(urls[:cap]):
                if early is not None and tried >= early and state["n"] == start:
                    break
                yielded += 1
                yield Candidate(url, "page", retailer.name, catalog=retailer.host in known)
                if state["n"] >= target:
                    break
            if state["n"] >= target:
                break
            if options.report is not None:
                options.report["dropped"] = options.report.get("dropped", 0) + 1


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


def product_pages(urls: list[str]) -> list[str]:
    """Sitemap URLs that are single products: the product-shaped ones when a sitemap has any,
    otherwise every URL that is not a store, browse, brand or content page."""
    shaped = [url for url in urls if looks_like_product(url)]
    if shaped:
        return shaped
    return [
        url
        for url in urls
        if _product_page(url)
        and not any(part in urlsplit(url).path.casefold() for part in _NOT_PRODUCT_PARTS)
    ]


def looks_like_product(url: str) -> bool:
    """A link whose path or query names a product, as retail sites mark product pages."""
    parts = urlsplit(url)
    path = parts.path.casefold()
    if not _product_page(url):
        return False
    if any(part in path for part in _PRODUCT_PARTS):
        return True
    return any(key.casefold() in _PRODUCT_KEYS for key, _ in parse_qsl(parts.query))


def _product_page(url: str) -> bool:
    path = urlsplit(url).path.casefold()
    if not path or path.endswith((".xml", ".xml.gz", ".gz")):
        return False
    return not any(part in path for part in _SKIP)


def _root(xml: str) -> str:
    try:
        root = fromstring(xml)
    except ParseError as exc:
        raise Reject("product sitemap is not XML") from exc
    return str(root.tag).rsplit("}", 1)[-1].casefold()


_EXCLUDED = ("price", "stock", "availability", "delivery")


# A specification label is a few words on one line. Home Depot's product pages also carry
# table rows with 92- and 113-character labels, one spanning two lines; questions drawn from
# them failed the cross-vendor check on all three tries (pilot 2026-12-12).
SPEC_LABEL_MAX = 60
SPEC_VALUE_MAX = 120


def _spec_ok(row: SpecRow, page: PageView) -> bool:
    if len(row.label) > SPEC_LABEL_MAX or len(row.value) > SPEC_VALUE_MAX:
        return False
    if "\n" in row.label or "\n" in row.value:
        return False
    label = row.label.casefold()
    value = row.value.casefold()
    if not label or not value or any(part in label for part in _EXCLUDED):
        return False
    haystack = f"{page.url} {page.title}".casefold()
    return value not in haystack and label not in haystack


def _ranged(price: str | None) -> bool:
    if price is None:
        return False
    text = price.casefold()
    return " - " in text or text.startswith("from ") or " to " in text


def retailer_pages(
    fetch: Fetch, host: str, category: Callable[[str], list[str]] | None = None
) -> list[str]:
    """Product pages, real product links first: the sitemap's, then those on the home page and
    up to three category pages, and only then the sitemap's other item pages. Home Depot's
    sitemaps held store, browse and collection pages while its home page linked products
    (overnight pilot, 2026-12-11)."""
    listed = _collected(fetch, host)
    shaped = distinct_products(url for url in listed if looks_like_product(url))
    if len(shaped) >= 3:
        return shaped
    if category is not None:
        linked = distinct_products(_linked_products(category, host))
        if len(linked) >= 3:
            return linked
    items = distinct_products(product_pages(listed))
    if len(items) >= 3:
        return items
    raise Reject("no product sitemap")


def distinct_products(urls: Iterable[str]) -> list[str]:
    """One URL per product, in sorted order. Tracking parameters do not make a new product;
    a product key in the query (sku, pid) does. Home Depot's home page linked one product
    three times with different tracking parameters (pilot 2026-12-12)."""
    chosen: dict[ProductKey, str] = {}
    for url in sorted(set(urls)):
        chosen.setdefault(product_key(url), url)
    return sorted(chosen.values())


ProductKey = tuple[str, str, tuple[tuple[str, str], ...]]


def product_key(url: str) -> ProductKey:
    """One product's identity: host without "www.", path, and the product keys in its query."""
    parts = urlsplit(url)
    query = parse_qsl(parts.query)
    keys = tuple(sorted((k.casefold(), v) for k, v in query if k.casefold() in _PRODUCT_KEYS))
    host = (parts.hostname or "").removeprefix("www.")
    return host, parts.path.rstrip("/"), keys


def _linked_products(category: Callable[[str], list[str]], host: str) -> list[str]:
    try:
        home = category(host)
    except Reject:
        return []
    found = {url for url in home if looks_like_product(url)}
    if len(found) < 3:
        for hub in _hubs(home, host):
            with contextlib.suppress(Reject):
                found |= {url for url in category(hub) if looks_like_product(url)}
    return sorted(found)


def _hubs(links: list[str], host: str) -> list[str]:
    """Up to three same-site category pages, in sorted order so a replayed draw reads the same."""
    same = sorted(
        {url for url in links if _same_site(url, host) and _product_page(url)}
        - {url for url in links if looks_like_product(url)}
    )
    marked = [
        url for url in same if any(part in urlsplit(url).path.casefold() for part in _HUB_PARTS)
    ]
    return marked[:_HUBS]


def _same_site(url: str, host: str) -> bool:
    found = (urlsplit(url).hostname or "").removeprefix("www.")
    return found == host.removeprefix("www.")


def _fetched(fetch: Fetch, url: str) -> str:
    """One sitemap or robots.txt. A server error or a stalled transfer skips this URL like a
    refusal does, so the retailer falls back to its category page. In the pilot draw
    (2026-12-10) one sitemap answered HTTP 500 and rei.com sent no byte to any sitemap URL;
    retrying either paused the draw every three minutes with no end."""
    try:
        return fetch(url)
    except DownloadFailed as failure:
        raise Reject("product sitemap refused") from failure
    except QuotaError as failure:
        # A retailer's 429 on its own sitemap is a refusal too: an uncounted quota pause
        # retried it every 10 minutes in the first scored draw (2026-12-12).
        raise Reject("product sitemap refused (rate limited)") from failure


# A large retailer's sitemap index lists hundreds of child sitemaps; reading them all held the
# first scored draw for over 30 minutes on one retailer (2026-12-12). Product-named children
# come first, and reading stops at either bound.
SITEMAP_FILES = 12
ENOUGH_PAGES = 300
_PRODUCT_SITEMAP = re.compile(r"product|pdp|item|sku|catalog", re.I)


def _product_sitemap(url: str) -> bool:
    # "sitemap" itself contains "item": test the file name without it.
    name = urlsplit(url).path.rsplit("/", 1)[-1].casefold().replace("sitemap", "")
    return bool(_PRODUCT_SITEMAP.search(name))


def _collected(fetch: Fetch, host: str) -> list[str]:
    seeds = [f"https://{host}/sitemap.xml", f"https://{host}/sitemap.xml.gz"]
    with contextlib.suppress(Reject):
        seeds.extend(robots_sitemaps(_fetched(fetch, f"https://{host}/robots.txt")))
    pages: list[str] = []
    seen: set[str] = set()
    pending = list(dict.fromkeys(seeds))
    depth = dict.fromkeys(pending, 0)
    while pending and len(seen) < SITEMAP_FILES and len(set(pages)) < ENOUGH_PAGES:
        url = pending.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            xml = _fetched(fetch, url)
            pages.extend(product_urls(xml))
            children = child_sitemaps(xml) if depth[url] == 0 else []
        except Reject:
            continue
        ordered = sorted(children, key=lambda c: (not _product_sitemap(c), c))
        for child in ordered:
            depth.setdefault(child, 1)
            pending.append(child)
    return sorted(set(pages))


# W1's second cycle (PROTOCOL-3, 2026-12-13). It opens only after the first pass over the sheet
# ends. In that pass 41 of 51 retailers yielded no product URL: their home and category reads
# kept the first 80 links, mostly menus, and 13 home reads redirected ("wrong tab"). Most
# retailers that yielded URLs showed no specification row the first extractor could read.
SECOND_KIND = "page-wide"
SECOND_PER_RETAILER = 3
SECOND_EARLY_LEAVE = 3
SECOND_TRIES = 12
# Product paths the first cycle's list missed: Wayfair /pdp/, Nike /t/, O'Reilly /detail/,
# QVC's .product. pages, Harbor Freight's -12345.html, Crate and Barrel's /s123456.
_WIDE_PRODUCT_PARTS = ("/pdp/", "/t/", "/detail/", "/details/", ".product.")
_WIDE_PRODUCT_PATH = re.compile(r"(?:-\d{5,}\.html|/s\d{6,}|/\d{6,})/?$")
_WIDE_HUB_PARTS = (*_HUB_PARTS, "/cp/", "/cat/", "/catalog", "/dept/", "/sb0/", "/sb1/", "/pl/")


@dataclass(frozen=True)
class SecondRun:
    """The second cycle's wide category reader, the shared kept count and the used pages."""

    category: Callable[[str], list[str]] | None
    kept: dict[str, int]
    # Product URLs the first cycle already drew; read when the cycle opens.
    used: Callable[[], Iterable[str]] = tuple
    # Product URLs of the first cycle's kept questions; read when the later passes open.
    first_kept: Callable[[], Iterable[str]] = tuple


def wide_product(url: str) -> bool:
    if looks_like_product(url):
        return True
    if not _product_page(url):
        return False
    path = urlsplit(url).path.casefold()
    if any(part in path for part in _NOT_PRODUCT_PARTS) or any(
        part in path for part in _WIDE_HUB_PARTS
    ):
        return False
    return any(part in path for part in _WIDE_PRODUCT_PARTS) or bool(
        _WIDE_PRODUCT_PATH.search(path)
    )


def second_candidates(
    fetch: Fetch,
    sheet: str,
    catalog: str,
    blocked: Callable[[str], bool],
    rng: random.Random,
    run: SecondRun,
) -> Iterator[Candidate]:
    """Every eligible retailer again in a new seeded order, with pages the first cycle missed.

    A retailer gives at most SECOND_PER_RETAILER more questions, is left after
    SECOND_EARLY_LEAVE tries with no keep, and takes at most SECOND_TRIES tries.
    """
    known = shop_hosts(catalog)
    retailers = [item for item in parse_retailers(sheet) if not blocked(item.host)]
    rng.shuffle(retailers)
    used: set[ProductKey] | None = None
    state = run.kept
    gave: set[str] = set()
    for retailer in retailers:
        if used is None:
            used = {product_key(url) for url in run.used()}
        try:
            urls = second_pages(fetch, retailer.host, run.category, used)
        except Reject:
            continue
        rng.shuffle(urls)
        start = state["n"]
        target = start + SECOND_PER_RETAILER
        for tried, url in enumerate(urls[:SECOND_TRIES]):
            if tried >= SECOND_EARLY_LEAVE and state["n"] == start:
                break
            used.add(product_key(url))
            yield Candidate(url, SECOND_KIND, retailer.name, catalog=retailer.host in known)
            if state["n"] >= target:
                break
        if state["n"] > start:
            gave.add(retailer.host)
    if used is None:
        return
    # Later passes (PROTOCOL-3, 2026-12-13) start only here, so the yields above replay as drawn.
    first = [urlsplit(url).hostname or "" for url in run.first_kept()]
    keepers = [r for r in retailers if r.host in gave or any(_owns(r.host, h) for h in first)]
    yield from later_passes(fetch, keepers, known, rng, run, used)


def later_passes(
    fetch: Fetch,
    keepers: list[Retailer],
    known: frozenset[str],
    rng: random.Random,
    run: SecondRun,
    used: set[ProductKey],
) -> Iterator[Candidate]:
    """Pass 3 and on: the retailers with a kept W1 question, in the second cycle's order, with
    the same limits. A retailer with no fresh page drops out; a pass with no candidate ends."""
    state = run.kept
    number = 3
    while keepers:
        live: list[Retailer] = []
        for retailer in keepers:
            try:
                urls = later_pages(fetch, retailer.host, run.category, used, rng)
            except Reject:
                continue
            live.append(retailer)
            start = state["n"]
            target = start + SECOND_PER_RETAILER
            for tried, url in enumerate(urls[:SECOND_TRIES]):
                if tried >= SECOND_EARLY_LEAVE and state["n"] == start:
                    break
                used.add(product_key(url))
                yield Candidate(
                    url,
                    SECOND_KIND,
                    retailer.name,
                    catalog=retailer.host in known,
                    shop_pass=number,
                )
                if state["n"] >= target:
                    break
        keepers = live
        number += 1


def later_pages(
    fetch: Fetch,
    host: str,
    category: Callable[[str], list[str]] | None,
    used: set[ProductKey],
    rng: random.Random,
) -> list[str]:
    """Every fresh page the second cycle's readers find, not only the first list with three:
    the sitemaps' wide product paths, then the wide home and category reads, then the
    sitemaps' other item pages. Each group is shuffled on its own."""
    listed = _collected(fetch, host)
    groups = (
        [url for url in listed if wide_product(url)],
        _wide_linked(category, host) if category is not None else [],
        product_pages(listed),
    )
    seen = set(used)
    found: list[str] = []
    for group in groups:
        fresh = [url for url in distinct_products(group) if product_key(url) not in seen]
        rng.shuffle(fresh)
        seen.update(product_key(url) for url in fresh)
        found.extend(fresh)
    if not found:
        raise Reject("no fresh product page")
    return found


def _owns(host: str, found: str) -> bool:
    """Whether a page host belongs to a retailer's domain: itself or a subdomain."""
    mine, theirs = host_key(host), host_key(found)
    return bool(theirs) and (theirs == mine or theirs.endswith(f".{mine}"))


def second_pages(
    fetch: Fetch,
    host: str,
    category: Callable[[str], list[str]] | None,
    used: set[ProductKey],
) -> list[str]:
    """retailer_pages' order with wider product paths, wide link reads, and no used page."""

    def fresh(urls: Iterable[str]) -> list[str]:
        return [url for url in distinct_products(urls) if product_key(url) not in used]

    listed = _collected(fetch, host)
    shaped = fresh(url for url in listed if wide_product(url))
    if len(shaped) >= 3:
        return shaped
    linked = fresh(_wide_linked(category, host)) if category is not None else []
    if len(linked) >= 3:
        return linked
    items = fresh(product_pages(listed))
    if len(items) >= 3:
        return items
    # A retailer the first cycle nearly used up still offers its last fresh pages.
    for found in (shaped, linked, items):
        if found:
            return found
    raise Reject("no product sitemap")


def _wide_linked(category: Callable[[str], list[str]], host: str) -> list[str]:
    try:
        home = category(host)
    except Reject:
        return []
    found = {url for url in home if _same_site(url, host) and wide_product(url)}
    if len(found) < 3:
        for hub in _wide_hubs(home, host):
            with contextlib.suppress(Reject):
                found |= {
                    url for url in category(hub) if _same_site(url, host) and wide_product(url)
                }
    return sorted(found)


def _wide_hubs(links: list[str], host: str) -> list[str]:
    same = sorted(
        {url for url in links if _same_site(url, host) and _product_page(url)}
        - {url for url in links if wide_product(url)}
    )
    marked = [
        url
        for url in same
        if any(part in urlsplit(url).path.casefold() for part in _WIDE_HUB_PARTS)
    ]
    return marked[:_HUBS]
