"""Walmart search rows from the page's own state (`__NEXT_DATA__` item stacks)."""

import json
import logging
import re
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Any

from hearth.offers.products.contracts import Condition, Listing, ProductPage, SoldBy
from hearth.offers.products.rows import absolute, listing, stock
from hearth.offers.products.text import plain_amount

log = logging.getLogger(__name__)
SOURCE = "walmart"
STORE = "Walmart"
# Walmart's conditionV2 codes as its badges name them: Restored, Open Box, Pre-Owned.
_CONDITIONS: Mapping[str, Condition] = {
    "1": "new",
    "5": "refurbished",
    "9": "open box",
    "11": "used",
}
_SALE_BADGES = ("rollback", "clearance", "deal", "reduced price")


def _items(page: ProductPage) -> Iterator[Mapping[str, Any]]:
    for text in page.state:
        try:
            data = json.loads(text)
            stacks = data["props"]["pageProps"]["initialData"]["searchResult"]["itemStacks"]
        except (ValueError, KeyError, TypeError):
            continue
        for stack in stacks if isinstance(stacks, list) else ():
            for item in stack.get("items") or () if isinstance(stack, dict) else ():
                if isinstance(item, dict) and item.get("__typename") == "Product":
                    yield item


def _lines(item: Mapping[str, Any]) -> dict[str, Decimal]:
    details = (item.get("priceInfo") or {}).get("priceDetails") or {}
    if details.get("currency") != "USD":
        return {}
    found: dict[str, Decimal] = {}
    for line in details.get("priceLines") or ():
        values = line.get("values") or () if isinstance(line, dict) else ()
        amount = plain_amount(values[0].get("value")) if values else None
        if amount is not None:
            found.setdefault(str(line.get("lineType")), amount)
    return found


def _badges(item: Mapping[str, Any]) -> tuple[str, ...]:
    groups = (item.get("badges") or {}).get("groupsV2") or ()
    texts = (
        " ".join(" ".join(str(c.get("value") or "") for c in m.get("content") or ()).split())
        for g in groups
        for m in g.get("members") or ()
    )
    return tuple(t for t in texts if t)


def _stock(data: object, texts: tuple[str, ...]) -> str | None:
    """The page data's stock word, and the card's own words when they say otherwise."""
    shown = stock(texts)
    if not isinstance(data, str):
        return shown
    if shown and shown.casefold() != data.casefold() and data.casefold() == "in stock":
        return f'{data} in the page data; "{shown}" in the page text'
    return data


def _seller(name: object) -> SoldBy | None:
    """A marketplace seller's name is never kept; Walmart's own offers say Walmart.com."""
    if not isinstance(name, str) or not name.strip():
        return None
    return "store" if name == "Walmart.com" else "marketplace seller"


def _row(page: ProductPage, item: Mapping[str, Any], texts: tuple[str, ...] = ()) -> Listing | None:
    lines = _lines(item)
    price = lines.get("DISCOUNTED_PRICE") or lines.get("CURRENT_PRICE")
    name, item_id = item.get("name"), str(item.get("usItemId") or "")
    url = absolute(page, str(item.get("canonicalUrl") or ""), SOURCE)
    if price is None or not isinstance(name, str) or not item_id.isdigit() or url is None:
        return None
    badges = _badges(item)
    regular = lines.get("COMPARISON")
    marked = regular is not None and regular > price
    shipping = "free shipping" if any("free shipping" in b.casefold() for b in badges) else None
    if "SHIPPING" in lines:
        shipping = f"shipping ${lines['SHIPPING']}"
    marker = item.get("conditionV2")
    code = marker.get("code") if isinstance(marker, dict) else marker
    stated = _CONDITIONS.get(str(code)) if type(code) in {int, str} else None
    words = next(
        (b for b in badges if b.split(":")[0] in {"Restored", "Open Box", "Pre-Owned"}), None
    )
    return listing(
        page,
        SOURCE,
        STORE,
        f"item {item_id} in the page state",
        title=" ".join(name.split()),
        price=price,
        url=url,
        regular=regular if marked else None,
        regular_label="was" if marked else None,
        sale=marked or any(b.casefold() in _SALE_BADGES for b in badges),
        condition=stated,
        condition_text=words
        or ("unrecognized condition" if code is not None and stated is None else None),
        stock=_stock((item.get("availabilityStatusV2") or {}).get("display"), texts),
        shipping=shipping,
        sold_by=_seller(item.get("sellerName")),
        item_id=item_id,
    )


def _card_id(href: str) -> str:
    found = re.search(r"/ip/(?:[^/?#]+/)?(\d+)", href)
    return found[1] if found else ""


def parse(page: ProductPage) -> tuple[Listing, ...]:
    rows: dict[str, Listing] = {}
    cards = {_card_id(c.href): c.texts for c in page.cards}
    for item in _items(page):
        try:
            row = _row(page, item, cards.get(str(item.get("usItemId") or ""), ()))
        except (ValueError, TypeError, AttributeError) as exc:
            log.debug("Skipping a Walmart item (%s)", type(exc).__name__)
            continue
        if row and row.item_id and row.item_id not in rows:
            rows[row.item_id] = row
    return tuple(rows.values())
