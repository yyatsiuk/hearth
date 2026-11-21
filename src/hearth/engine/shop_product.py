"""Product declarations in the ordinary Amazon and Walmart item pages."""

import json
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from hearth.engine.snapshot import Node, text_content, walk
from hearth.engine.urls import clean_url

log = logging.getLogger(__name__)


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
    by_id = {n.attrs["id"]: n for n in nodes if "id" in n.attrs}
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
    rating = by_id.get("acrPopover")
    count = by_id.get("acrCustomerReviewText")
    reviews = (
        re.fullmatch(r"([\d,]+) reviews?", count.attrs.get("aria-label", ""), re.I)
        if count and count.rect
        else None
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
        "aggregateRating": {
            "ratingValue": rating.attrs.get("title") if rating and rating.rect else None,
            "reviewCount": reviews[1] if reviews else None,
        },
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
        match = re.search(r"/dp/([A-Z0-9]{10})(?:/|$)", parts.path)
        item = _amazon(nodes, match[1]) if match else None
        return ("Amazon product page", item) if item else None
    return None
