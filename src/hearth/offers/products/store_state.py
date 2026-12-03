"""Who sells each card's offer, from the search page's own data (Best Buy, Newegg).

Measured on 2026-11-26 search pages: Best Buy's server data (Apollo's SSR transport script)
gives each rendered product's sellers as "1P" (Best Buy) or "3P" (a marketplace seller), and
Newegg's `window.__initialState__` script names a product's `Seller` when a
marketplace seller lists it and leaves it empty for Newegg's own items. A seller's name is
never kept.
"""

import json
import logging
import re
from collections.abc import Iterator, Mapping
from decimal import Decimal
from functools import lru_cache
from typing import Any

from hearth.offers.products.contracts import Condition, SoldBy
from hearth.offers.products.text import plain_amount

log = logging.getLogger(__name__)
BESTBUY_STATE = '(window[Symbol.for("ApolloSSRDataTransport")]'
NEWEGG_STATE = "window.__initialState__"
_UNDEFINED = re.compile(r"([:\[,]\s*)undefined(?=\s*[,}\]])")
_CLASSES: Mapping[str, SoldBy] = {"1P": "store", "3P": "marketplace seller"}
_CONDITIONS: Mapping[str, Condition] = {
    "new": "new",
    "refurbished": "refurbished",
    "used": "used",
    "open box": "open box",
}
_NEWEGG_ITEM = re.compile(r"^(\d{2})-(\d{3})-(\d{3})$")


def _loads(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        log.debug("A store's page data was not JSON")
        return None


def _walk(value: Any, kind: str) -> Iterator[Mapping[str, Any]]:
    if isinstance(value, dict):
        if value.get("__typename") == kind:
            yield value
        for item in value.values():
            yield from _walk(item, kind)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, kind)


BestBuyTerms = tuple[SoldBy | None, Condition | None, bool]


def _bestbuy_rows(product: Mapping[str, Any]) -> Iterator[tuple[tuple[str, str], BestBuyTerms]]:
    code = product.get("bsin")
    group = product.get("bsinProduct")
    if not isinstance(code, str) or not isinstance(group, dict):
        return
    offers = group.get("products")
    for row in offers if isinstance(offers, list) else ():
        if not isinstance(row, dict) or not isinstance(sku := row.get("skuId"), str) or not sku:
            continue
        seller = row.get("seller")
        kind = seller.get("classification") if isinstance(seller, dict) else None
        label = row.get("condition")
        value = label.get("type") if isinstance(label, dict) else None
        terms = _CLASSES.get(str(kind)), _CONDITIONS.get(str(value).casefold().replace("_", " "))
        known_terms = (*terms, bool(label and terms[1] is None))
        yield (code, sku), known_terms
        if sku == product.get("skuId"):
            yield (code, ""), known_terms


@lru_cache(maxsize=16)
def bestbuy_offers(state: tuple[str, ...]) -> Mapping[tuple[str, str], BestBuyTerms]:
    """Index named SKUs and the displayed default separately. Conflicting terms are unknown."""
    found: dict[tuple[str, str], BestBuyTerms] = {}
    for text in state:
        if not text.startswith(BESTBUY_STATE) or "SearchDetailedProduct" not in text:
            continue
        data = _loads(_UNDEFINED.sub(r"\1null", text[text.find(".push(") + 6 : text.rfind(")")]))
        for item in _walk(data, "SearchDetailedProduct"):
            product = item.get("product")
            if isinstance(product, dict):
                for key, terms in _bestbuy_rows(product):
                    found[key] = terms if found.get(key, terms) == terms else (None, None, True)
    return found


def _newegg_keys(cell: Mapping[str, Any]) -> Iterator[str]:
    """The keys a card's address uses: N82E168 and the item digits, or the parent item."""
    for key in (cell.get("Item"), cell.get("ParentItem")):
        if isinstance(key, str) and key:
            yield key
            if match := _NEWEGG_ITEM.match(key):
                yield f"N82E168{''.join(match.groups())}"


def _selected_new(properties: Any) -> bool:
    if not isinstance(properties, list):
        return False
    for group in properties:
        if not isinstance(group, dict) or group.get("Name") != "Condition":
            continue
        options = group.get("Children")
        if isinstance(options, list):
            selected = [
                o.get("Name") for o in options if isinstance(o, dict) and o.get("Selected") is True
            ]
            return selected == ["New"]
    return False


def _newegg_seller(cell: Mapping[str, Any]) -> SoldBy | None:
    merchant = cell.get("Seller")
    if not isinstance(merchant, dict):
        return None
    name = merchant.get("SellerName")
    if isinstance(name, str) and name.strip():
        return "store" if name.strip().casefold() == "newegg" else "marketplace seller"
    if merchant.get("SellerId"):
        return "marketplace seller"
    # Newegg's own numbered stock uses an explicitly empty seller ID and null name.
    if (
        merchant.get("SellerId") == ""
        and "SellerName" in merchant
        and name is None
        and _NEWEGG_ITEM.fullmatch(str(cell.get("Item")))
    ):
        return "store"
    return None


NeweggQuote = tuple[str, str, Decimal]


@lru_cache(maxsize=16)
def newegg_offers(
    state: tuple[str, ...],
) -> tuple[Mapping[NeweggQuote, SoldBy], frozenset[NeweggQuote]]:
    """Join the catalog's active condition facet to exact items, excluding recommendation cards."""
    found: dict[NeweggQuote, SoldBy | None] = {}
    item_ids: dict[str, str] = {}
    ambiguous: set[str] = set()
    new: set[NeweggQuote] = set()
    for text in state:
        if not text.lstrip().startswith(NEWEGG_STATE):
            continue
        data = _loads(text.split("=", 1)[1].strip().rstrip(";"))
        if not isinstance(data, dict):
            continue
        products = data.get("Products")
        new_only = _selected_new(data.get("PropertyList"))
        for product in products if isinstance(products, list) else ():
            cell = product.get("ItemCell") if isinstance(product, dict) else None
            if not isinstance(cell, dict):
                continue
            seller = _newegg_seller(cell)
            description = cell.get("Description")
            title = description.get("Title") if isinstance(description, dict) else None
            price = plain_amount(cell.get("FinalPrice"))
            for key in _newegg_keys(cell):
                child = str(cell.get("Item", ""))
                if not child or child != item_ids.setdefault(key, child):
                    ambiguous.add(key)
                if isinstance(title, str) and price is not None:
                    quote = (key, title, price)
                    if found.setdefault(quote, seller) != seller:
                        ambiguous.add(key)
                    if new_only:
                        new.add(quote)
    return (
        {k: seller for k, seller in found.items() if k[0] not in ambiguous and seller is not None},
        frozenset(terms for terms in new if terms[0] not in ambiguous),
    )
