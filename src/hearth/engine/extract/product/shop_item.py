"""Product address identity and declarations in shop-specific page data."""

import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from hearth.config.connected_browser.catalog import product_target, public_shop
from hearth.engine.archive import wayback
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk
from hearth.engine.urls import clean_url

log = logging.getLogger(__name__)

_ITEM_KEYS = {"sku", "skuid", "id", "itemid", "productid"}


def _address_has_sku(path: str, query: str, sku: str) -> bool:
    # Match a whole identifier, never a substring of another SKU or a search term.
    path = unquote(path)
    return (
        sku in path and re.search(r"(?<!\w)" + re.escape(sku) + r"(?!\w)", path) is not None
    ) or any(k.casefold() in _ITEM_KEYS and v == sku for k, v in parse_qsl(query))


def _selectors(query: str) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for key, value in parse_qsl(query, keep_blank_values=True):
        result.setdefault(key.casefold(), []).append(value)
    return result


def _selectors_conflict(page: str, target: str, sku: str, sku_match: bool) -> bool:
    left, right = _selectors(page), _selectors(target)
    # Selectors can distinguish products behind one endpoint. Compare repeated keys too.
    if any(left[k] != right[k] for k in left.keys() & right.keys()):
        return True
    left_ids, right_ids = ({v for k in p.keys() & _ITEM_KEYS for v in p[k]} for p in (left, right))
    if left_ids and right_ids:
        return left_ids != right_ids
    # A page's query or labelled SKU can independently confirm a one-sided selector.
    return bool(left_ids or right_ids) and not (sku_match and (left_ids or right_ids) == {sku})


def matches_page(  # noqa: PLR0911 - ordered checks reject conflicting item identities
    link: str, url: str, canonical: str, *, product: bool = False, sku: str = "", page_sku: str = ""
) -> bool:
    if capture := wayback.snapshot_of(url):
        if link.startswith("/web/"):
            link = clean_url(link, url) or link
        link, url = wayback.unwrap(link), capture.original
    page = (clean_url(url) or "").partition("#")[0]
    parts = urlsplit(page)
    sku_match = bool(sku) and (sku == page_sku or _address_has_sku(parts.path, parts.query, sku))
    if not link:
        return sku_match
    target = (clean_url(link, url) or "").partition("#")[0]
    dest = urlsplit(target)
    if not target or not parts.netloc or not dest.netloc:
        return False
    if parts.netloc != dest.netloc:
        return sku_match
    if target.rstrip("/") == page.rstrip("/"):
        return True
    if product and _selectors_conflict(parts.query, dest.query, sku, sku_match):
        return False
    # Catalog routes remove decorative suffixes such as a shared slug after the ID.
    # Some retain the slug *before* their terminal ID in the normalized target.
    origin = f"{parts.scheme}://{parts.netloc}"
    if layout := public_shop(page):
        own = product_target(origin, layout, page.partition("?")[0])
        other = product_target(origin, layout, target.partition("?")[0])
        if own and other and own.rsplit("/", 1)[-1] != other.rsplit("/", 1)[-1]:
            return False
        if (own := product_target(origin, layout, page)) and own == product_target(
            origin, layout, target
        ):
            return True
    if product:
        # A changed slug can retain the terminal item identifier.
        leaf = parts.path.rstrip("/").rsplit("/", 1)[-1]
        if leaf and leaf == dest.path.rstrip("/").rsplit("/", 1)[-1]:
            return True
    return sku_match or target.rstrip("/") == canonical.rstrip("/")


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _visible(node: Node | None) -> str:
    if not node:
        return ""
    return " ".join(" ".join(n.text for n in walk(node) if n.tag == "#text" and n.rect).split())


def _walmart(nodes: Sequence[Node], url: str, item_id: str) -> dict[str, Any] | None:
    script = next(
        (
            n
            for n in nodes
            if n.tag == "script"
            and n.attrs.get("id") == "__NEXT_DATA__"
            and n.attrs.get("type") == "application/json"
        ),
        None,
    )
    if not script:
        return None
    text = text_content(script)
    # The milk item contained 360 kB including recommendations. Only the named primary
    # item is read; parsing never evaluates JS, fetches a URL, or scans for arbitrary prices.
    if len(text) > 2_000_000:
        return None
    try:
        data = _mapping(json.loads(text))
    except (ValueError, RecursionError) as exc:
        log.debug("Cannot read product state (%s)", type(exc).__name__)
        return None
    for key in ("props", "pageProps", "initialData", "data"):
        data = _mapping(data.get(key))
    item = _mapping(data.get("product"))
    canonical = item.get("canonicalUrl")
    if str(item.get("usItemId")) != item_id or not isinstance(canonical, str):
        return None
    target = clean_url(canonical, url)
    if (
        not target
        or urlsplit(target).netloc != urlsplit(url).netloc
        or urlsplit(target).path.rstrip("/").split("/")[-1] != item_id
    ):
        return None
    price = _mapping(_mapping(item.get("priceInfo")).get("currentPrice"))
    reviews = _mapping(data.get("reviews"))
    return {
        "name": item.get("name"),
        "brand": item.get("brand"),
        "description": item.get("shortDescription"),
        "aggregateRating": {
            "ratingValue": item.get("averageRating"),
            "ratingCount": item.get("numberOfReviews"),
            "reviewCount": reviews.get("reviewsWithTextCount"),
        },
        "offers": {
            "price": price.get("price"),
            "priceCurrency": price.get("currencyUnit"),
            "availability": item.get("availabilityStatus"),
            "seller": item.get("sellerDisplayName"),
        },
    }


def _amazon(nodes: Sequence[Node], asin: str) -> dict[str, Any] | None:
    # Responsive layouts can repeat IDs in a hidden copy after the desktop item.
    by_id = {n.attrs["id"]: n for n in reversed(nodes) if "id" in n.attrs and n.rect}
    title = _visible(by_id.get("productTitle"))
    if not title:
        return None
    prices = set()
    for node in nodes:
        if node.tag != "form":
            continue
        values = {
            n.attrs.get("name"): n.attrs.get("value", "") for n in walk(node) if n.tag == "input"
        }
        if values.get("items[0.base][asin]") == asin:
            amount = values.get("items[0.base][customerVisiblePrice][amount]")
            if amount:
                prices.add(
                    (amount, values.get("items[0.base][customerVisiblePrice][currencyCode]"))
                )
    amount, currency = next(iter(prices)) if len(prices) == 1 else (None, None)
    region = by_id.get("corePrice_feature_div")
    display = (
        next(
            (
                _visible(n)
                for n in walk(region)
                if "a-offscreen" in n.attrs.get("class", "").split() and n.rect
            ),
            "",
        )
        if region
        else ""
    )
    merchant = by_id.get("merchantInfoFeature_feature_div")
    seller = None
    if merchant and any(
        _visible(n).lower() in {"sold by", "shipper / seller"}
        for n in walk(merchant)
        if "offer-display-feature-label" in n.attrs.get("class", "").split()
    ):
        seller = next(
            (
                _visible(n)
                for n in walk(merchant)
                if n.rect
                and "offer-display-feature-text-message" in n.attrs.get("class", "").split()
            ),
            None,
        )
    return {
        "name": title,
        "displayedPrice": display,
        "description": _visible(by_id.get("feature-bullets")),
        "offers": {
            "price": amount,
            "priceCurrency": currency,
            "availability": _visible(by_id.get("availability")),
            "seller": seller,
        },
    }


def shop_item(url: str, nodes: Sequence[Node]) -> tuple[str, dict[str, Any]] | None:
    parts = urlsplit(url)
    if parts.hostname in {"www.walmart.com", "walmart.com"}:
        match = re.fullmatch(r"/ip/(?:[^/]+/)?(\d+)/?", parts.path)
        item = _walmart(nodes, url, match[1]) if match else None
        return ("Walmart page state", item) if item else None
    if parts.hostname and parts.hostname.removeprefix("www.") in {
        "amazon.com",
        "amazon.co.uk",
        "amazon.de",
        "amazon.ca",
    }:
        match = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)", parts.path)
        item = _amazon(nodes, match[1]) if match else None
        return ("Amazon product page", item) if item else None
    return None
