"""Bing Shopping's result grid: each card names the merchant that sells the offer.

Only the organic grid is read. The sponsored strip above it links through ad redirects and
cuts its titles short, so its rows could not be placed with confidence.
"""

import re

from hearth.offers.products.contracts import Card, Listing, ProductPage, SoldBy
from hearth.offers.products.rows import PRICE_PIECE, absolute, listing, title
from hearth.offers.products.text import money

SOURCE = "bing"
VIA = "Bing Shopping"
# Merchant names as Bing prints them, folded onto the stores hearth also reads directly.
_MERCHANTS = (
    (re.compile(r"^walmart\b", re.I), "Walmart"),
    (re.compile(r"^best ?buy\b", re.I), "Best Buy"),
    (re.compile(r"^b ?& ?h\b", re.I), "B&H Photo"),
    (re.compile(r"^newegg\b", re.I), "Newegg"),
    (re.compile(r"^target\b", re.I), "Target"),
    (re.compile(r"^amazon\b", re.I), "Amazon"),
)
# Platforms where the offer belongs to an individual seller, never named here ("eBay US" too).
_MARKETPLACES = re.compile(
    r"^(?:ebay|poshmark|mercari|facebook|offerup|etsy|temu|aliexpress|wish|depop)\b|marketplace",
    re.I,
)
# Retailers whose site mixes their own offers with marketplace sellers, and delivery apps:
# Bing's merchant name does not say who sells these.
_MIXED = re.compile(
    r"^(?:walmart|amazon|target|newegg|best ?buy|macy|kohl|bloomingdale|sam'?s club|doordash|"
    r"instacart|shipt|gopuff|uber)",
    re.I,
)
_CONDITION = re.compile(r"^(?:new|brand new|used|refurbished|renewed|open box|pre-owned)$", re.I)


def merchant(name: str) -> str:
    for pattern, store in _MERCHANTS:
        if pattern.search(name):
            return store
    return name


def _seller(name: str) -> SoldBy | None:
    """Bing's merchant is the seller: a marketplace platform's offer is a marketplace seller's,
    a single shop's is the shop's own; a mixed site's merchant name does not say."""
    if _MARKETPLACES.search(name):
        return "marketplace seller"
    return None if _MIXED.search(name) else "store"


def _merchant_piece(texts: tuple[str, ...]) -> str | None:
    """The last text piece after the prices that is a name, not a logo letter."""
    priced = [i for i, t in enumerate(texts) if PRICE_PIECE.match(t)]
    if not priced:
        return None
    names = [t for t in texts[priced[-1] + 1 :] if len(t) > 1 and not re.match(r"^[\d.·]", t)]
    return names[0] if names else None


def _row(page: ProductPage, index: int, card: Card) -> Listing | None:
    name = title(card)
    prices = [money(t) for t in card.texts if PRICE_PIECE.match(t)]
    seller = _merchant_piece(card.texts)
    goid = re.search(r"[?&]goid=(\d+)", card.href)
    if not name or not prices or prices[0] is None or not seller or not goid:
        return None
    # The card's link also carries the search words and a form code; the product id alone
    # opened the same product and merchant offer (goid 495692841315, read 2026-11-26). The
    # card carries no merchant link, only Bing's click-tracking redirects.
    url = absolute(page, f"/shop/productdetails?goid={goid[1]}", SOURCE)
    if url is None:
        return None
    price = prices[0]
    regular = prices[1] if len(prices) > 1 and "SALE" in card.texts else None
    store = merchant(seller)
    marked = regular is not None and regular > price
    return listing(
        page,
        SOURCE,
        store,
        f"card {index}",
        title=name,
        price=price,
        url=url,
        via=VIA,
        regular=regular if marked else None,
        regular_label="was" if marked else None,
        sale="SALE" in card.texts,
        condition_text=next((t for t in card.texts if _CONDITION.match(t)), None),
        sold_by=_seller(seller),
        item_id=goid[1],
    )


def parse(page: ProductPage) -> tuple[Listing, ...]:
    found: dict[str, Listing] = {}
    for index, card in enumerate(page.cards, start=1):
        row = _row(page, index, card)
        if row is not None and row.item_id not in found:
            found[row.item_id or row.url] = row
    return tuple(found.values())
