"""Settle a card's identity or variant from its product page's own Product data."""

import json
from collections.abc import Iterator, Mapping
from typing import Any

from hearth.engine.structured_data import ld_documents, ld_items, schema_types
from hearth.models import Document
from hearth.products.contracts import Listing, ProductPage

_IDS = (("gtin13", "gtin"), ("gtin12", "gtin"), ("gtin14", "gtin"), ("gtin", "gtin"))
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


def refine(listing: Listing, doc: Document) -> Listing:
    """The page's product name, colour, identifiers and stock, when it declares one product."""
    if not isinstance(doc, ProductPage) or not doc.ok:
        return listing
    items = list(_products(doc))
    if len(items) != 1:
        return listing
    item = items[0]
    ids = [(kind, v) for key, kind in _IDS if (v := _text(item.get(key)))]
    ids += [(kind, v) for kind in ("mpn", "sku", "model") if (v := _text(item.get(kind)))]
    name = _text(item.get("name"))
    locator = f"{listing.ref.locator}; product page {json.dumps(doc.url)}"
    return listing.model_copy(
        update={
            "title": name or listing.title,
            "colour": _text(item.get("color")) or listing.colour,
            "ids": tuple(dict.fromkeys((*listing.ids, *ids))),
            "stock": _availability(item) or listing.stock,
            "ref": listing.ref.model_copy(update={"locator": locator}),
        }
    )
