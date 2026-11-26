"""Settle a card's identity or variant from its product page's own Product data."""

import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

from hearth.engine.structured_data import ld_documents, ld_items, schema_types
from hearth.models import Document
from hearth.products.contracts import Listing, ProductPage

_IDS = (("gtin13", "gtin"), ("gtin12", "gtin"), ("gtin14", "gtin"), ("gtin", "gtin"))
# Measured 2026-11-26: Target, Walmart and Newegg product pages read through the public reader
# declared no Product JSON-LD, but their titles name the selected variant ("... - Black : Target").
_STORE_SUFFIX = re.compile(
    r"\s*[:|-]\s*(?:Target|Walmart\.com|Newegg\.com|B&H Photo Video|Best Buy)\s*$", re.I
)
_STOCK = {
    "instock": "In stock",
    "outofstock": "Out of stock",
    "soldout": "Sold out",
    "preorder": "Pre-order",
    "backorder": "Backordered",
    "limitedavailability": "Limited availability",
}


def _products(page: ProductPage) -> Iterator[Mapping[str, Any]]:
    for data in ld_documents(page.state):
        for item in ld_items(data):
            if schema_types(item.get("@type")) & {"Product", "ProductGroup"}:
                yield item


def _text(value: object) -> str | None:
    if isinstance(value, Mapping):
        value = value.get("name")
    return " ".join(value.split())[:200] if isinstance(value, str) and value.strip() else None


def _availability(item: Mapping[str, Any]) -> str | None:
    offers = item.get("offers")
    offer = offers[0] if isinstance(offers, list) and offers else offers
    if not isinstance(offer, Mapping):
        return None
    token = str(offer.get("availability", "")).rsplit("/", 1)[-1].casefold()
    return _STOCK.get(token)


def _title(doc: Document) -> str | None:
    if not doc.title or not _STORE_SUFFIX.search(doc.title):
        return None  # Only a title that ends with its store's name is the item's own title.
    return _text(_STORE_SUFFIX.sub("", doc.title))


def refine(listing: Listing, doc: Document) -> Listing:
    """The page's product name, colour, identifiers and stock, or its own title."""
    if not isinstance(doc, ProductPage) or not doc.ok:
        return listing
    items = list(_products(doc))
    item: Mapping[str, Any] = items[0] if len(items) == 1 else {}
    ids = [(kind, v) for key, kind in _IDS if (v := _text(item.get(key)))]
    ids += [(kind, v) for kind in ("mpn", "sku", "model") if (v := _text(item.get(kind)))]
    name = _text(item.get("name")) or _title(doc)
    if name is None:
        return listing
    locator = f"{listing.ref.locator}; product page {json.dumps(doc.url)}"
    return listing.model_copy(
        update={
            "title": name,
            "colour": _text(item.get("color")) or listing.colour,
            "ids": tuple(dict.fromkeys((*listing.ids, *ids))),
            "stock": _availability(item) or listing.stock,
            "ref": listing.ref.model_copy(update={"locator": locator}),
        }
    )
