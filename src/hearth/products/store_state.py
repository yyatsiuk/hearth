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
from functools import lru_cache
from typing import Any

from hearth.products.contracts import SoldBy

log = logging.getLogger(__name__)
BESTBUY_STATE = '(window[Symbol.for("ApolloSSRDataTransport")]'
NEWEGG_STATE = "window.__initialState__"
_UNDEFINED = re.compile(r"([:\[,]\s*)undefined(?=\s*[,}\]])")
_CLASSES: Mapping[str, SoldBy] = {"1P": "store", "3P": "marketplace seller"}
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


def _bestbuy_one(product: Mapping[str, Any]) -> tuple[str, SoldBy] | None:
    bsin, sku = product.get("bsin"), product.get("skuId")
    offers = (product.get("bsinProduct") or {}).get("products") or ()
    own = next((o for o in offers if isinstance(o, dict) and o.get("skuId") == sku), None)
    seller = _CLASSES.get(str(((own or {}).get("seller") or {}).get("classification")))
    return (bsin, seller) if isinstance(bsin, str) and seller else None


@lru_cache(maxsize=16)
def bestbuy_sellers(state: tuple[str, ...]) -> Mapping[str, SoldBy]:
    """Each rendered product's seller by its Best Buy product code (the "J7GSL57TGH" in its
    address)."""
    found: dict[str, SoldBy] = {}
    for text in state:
        if not text.startswith(BESTBUY_STATE) or "SearchDetailedProduct" not in text:
            continue
        data = _loads(_UNDEFINED.sub(r"\1null", text[text.find(".push(") + 6 : text.rfind(")")]))
        for item in _walk(data, "SearchDetailedProduct"):
            product = item.get("product")
            if isinstance(product, dict) and (pair := _bestbuy_one(product)):
                found.setdefault(*pair)
    return found


def _newegg_keys(cell: Mapping[str, Any]) -> Iterator[str]:
    """The keys a card's address uses: N82E168 and the item digits, or the parent item."""
    for key in (cell.get("Item"), cell.get("ParentItem")):
        if isinstance(key, str) and key:
            yield key
            if match := _NEWEGG_ITEM.match(key):
                yield f"N82E168{''.join(match.groups())}"


@lru_cache(maxsize=16)
def newegg_sellers(state: tuple[str, ...]) -> Mapping[str, SoldBy]:
    """Each product's seller by the item key in its Newegg address."""
    found: dict[str, SoldBy] = {}
    for text in state:
        if not text.lstrip().startswith(NEWEGG_STATE):
            continue
        data = _loads(text.split("=", 1)[1].strip().rstrip(";"))
        products = data.get("Products") if isinstance(data, dict) else None
        for product in products if isinstance(products, list) else ():
            cell = product.get("ItemCell") if isinstance(product, dict) else None
            if not isinstance(cell, dict) or not isinstance(cell.get("Seller"), dict):
                continue
            name = cell["Seller"].get("SellerName")
            seller: SoldBy = "marketplace seller" if name and name != "Newegg" else "store"
            for key in _newegg_keys(cell):
                found.setdefault(key, seller)
    return found
