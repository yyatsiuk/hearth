"""Resolve a search card with a price and variant from the same selected product."""

import json
import re
from collections.abc import Iterator, Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from hearth.engine.extract.structured_data import ld_documents, ld_items, schema_types
from hearth.models import Document
from hearth.offers.products.contracts import Condition, Listing, ProductPage, SoldBy
from hearth.offers.products.stock import unavailable
from hearth.offers.products.target_price import online_terms, selected_id
from hearth.offers.products.text import plain_amount

_STORE_SUFFIX = re.compile(
    r"\s*[:|-]\s*(?:Target|Walmart\.com|Newegg\.com|B&H Photo Video|Best Buy)\s*$", re.I
)
_STOCK = {
    "instock": "In stock",
    "outofstock": "Out of stock",
    "soldout": "Sold out",
    "discontinued": "Discontinued",
    "preorder": "Pre-order",
    "backorder": "Backordered",
    "limitedavailability": "Limited availability",
}


def _products(page: ProductPage) -> Iterator[Mapping[str, Any]]:
    for data in ld_documents(page.state):
        for item in ld_items(data):
            if "Product" in schema_types(item.get("@type")):
                yield item


def _text(value: object) -> str | None:
    if isinstance(value, Mapping):
        value = value.get("name")
    return " ".join(value.split())[:200] if isinstance(value, str) and value.strip() else None


def _valid_offer(offer: object, doc: Document) -> Mapping[str, Any]:
    if not isinstance(offer, Mapping) or schema_types(offer.get("@type")) != {"Offer"}:
        return {}
    if offer.get("itemOffered") or offer.get("eligibleQuantity") or offer.get("validForMemberTier"):
        return {}
    until = offer.get("priceValidUntil")
    if until:
        try:
            if date.fromisoformat(str(until)) < doc.fetched_at.date():
                return {}
        except ValueError:
            return {}
    return offer


def _same_page(row: Listing, doc: Document) -> bool:
    if row.source == "target":
        child = selected_id(row.url)
        return child is not None and child == selected_id(doc.final_url)
    return doc.final_url == row.url


def _at_price_terms(offers: object, price: Decimal | None, doc: Document) -> tuple[str, str | None]:
    """Terms shared by this SKU's offers at the visible price, without choosing a seller."""
    if price is None or not isinstance(offers, list):
        return "", None
    matches = [
        _valid_offer(entry, doc)
        for entry in offers
        if isinstance(entry, Mapping)
        and entry.get("priceCurrency") == "USD"
        and plain_amount(entry.get("price")) == price
    ]
    active = [
        entry
        for entry in matches
        if not unavailable(_STOCK.get(str(entry.get("availability")).rsplit("/", 1)[-1].casefold()))
    ]
    if matches and not active:
        return "", "Unavailable"
    terms = {str(entry.get("itemCondition") or "").rsplit("/", 1)[-1] for entry in active}
    if len(terms) == 1:
        return next(iter(terms)), None
    if terms and terms <= {"UsedCondition", "RefurbishedCondition"}:
        return "UsedCondition", None  # Both belong to the used market.
    if terms and terms <= {"UsedCondition", "RefurbishedCondition", "DamagedCondition"}:
        return "NonNewCondition", None
    return "", None


def refine(listing: Listing, doc: Document) -> Listing:
    """Never attach a newly identified variant to its family card's terms."""
    if not doc.ok or not _same_page(listing, doc):
        return listing
    title = _text(_STORE_SUFFIX.sub("", doc.title or ""))
    items = (
        [item for item in _products(doc) if _text(item.get("name")) == title]
        if isinstance(doc, ProductPage)
        else []
    )
    item = items[0] if len(items) == 1 else {}
    if not title:
        return listing
    if listing.source == "target" and str(item.get("sku")) != selected_id(doc.final_url):
        item = {}
    offers = item.get("offers")
    offer = _valid_offer(
        offers[0] if isinstance(offers, list) and len(offers) == 1 else offers, doc
    )
    price = plain_amount(offer.get("price")) if offer.get("priceCurrency") == "USD" else None
    stock = _STOCK.get(str(offer.get("availability")).rsplit("/", 1)[-1].casefold())
    label = "listed price"
    if listing.source == "target":
        displayed, stated = online_terms(doc, title)
        if displayed is not None:
            if price != displayed:
                # A different-priced offer may have another seller, condition and stock.
                offer = {}
                stock = None
            price, label = displayed, "online price"
        stock = stated or stock
    elif listing.source == "bhphoto":
        # The store can leave a new Offer in JSON-LD after withdrawing its retail listing.
        heading = re.search(r"^# .+$", doc.markdown, re.M)
        if heading:
            primary = re.split(r"^#{1,6} ", doc.markdown[heading.end() :], maxsplit=1, flags=re.M)[
                0
            ]
            if re.search(
                r"^Discontinued\s*\n\s*This item is only available in our used inventory\b",
                primary,
                re.M | re.I,
            ):
                stock = "Discontinued"
                title = heading[0][2:].strip()
    merchant: SoldBy | None = None
    seller = _text(offer.get("seller"))
    if seller:
        merchant = (
            "store" if seller.casefold() == listing.store.casefold() else "marketplace seller"
        )
    elif (
        listing.source == "target"
        and isinstance(doc, ProductPage)
        and doc.target_store_item
        and doc.target_store_item == selected_id(listing.url)
        and listing.sold_by != "marketplace seller"
        and not item.get("offers")
        and not re.search(
            r"\b(?:Target Plus[™®]? Partner|sold (?:(?:and |& )?shipped )?by)\b", doc.markdown, re.I
        )
    ):
        merchant = "store"
    same_title = (
        listing.source == "target"
        and not listing.price_range
        and listing.title.casefold() == title.casefold()
        and (not merchant or listing.sold_by in {None, merchant})
    )
    same_card = same_title and listing.item_id == selected_id(listing.url)
    if price is None and not unavailable(stock):
        if same_card and merchant == "store":
            return listing.model_copy(update={"sold_by": merchant})
        return listing
    item_condition = item.get("itemCondition") if offer or "offers" not in item else None
    condition = str(offer.get("itemCondition") or item_condition or "").rsplit("/", 1)[-1]
    if not offer:
        shared_condition, shared_stock = _at_price_terms(offers, price, doc)
        condition = condition or shared_condition
        stock = stock or shared_stock
    conditions: dict[str, Condition] = {
        "NewCondition": "new",
        "UsedCondition": "used",
        "RefurbishedCondition": "refurbished",
    }
    known_condition = conditions.get(condition)
    card_terms = same_card and listing.price == price
    # A family card can rule out the named offer even when it cannot confirm the child's stock.
    card_stock = same_title and listing.price == price and unavailable(listing.stock)
    keep_stock = not stock and (card_terms or card_stock)
    return Listing(
        source=listing.source,
        store=listing.store,
        via=listing.via,
        owner=listing.owner,
        title=title,
        url=listing.url,
        item_id=listing.item_id,
        colour=_text(item.get("color")),
        ids=tuple((k, value) for k in ("mpn", "sku", "model") if (value := _text(item.get(k)))),
        price=price if price is not None else listing.price,
        price_label=label,
        stock=listing.stock if keep_stock else stock,
        stock_where=listing.stock_where if keep_stock else None,
        condition=known_condition,
        sold_by=merchant,
        condition_text=(
            condition
            if condition and not known_condition
            else listing.condition_text
            if card_terms
            else None
        ),
        regular=listing.regular if card_terms else None,
        regular_label=listing.regular_label if card_terms else None,
        sale=card_terms and listing.sale,
        ref=listing.ref.model_copy(
            update={
                "url": doc.url,
                "read_at": doc.fetched_at,
                "locator": f"selected product on {json.dumps(doc.url)}",
            }
        ),
    )
