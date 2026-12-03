"""Rows from result cards: Best Buy, Target, Newegg and B&H.

Pickup and delivery dates are left out: each store answers them for a store or ZIP it picked
itself. A stock line is kept as the page words it, and the store it names, which Target chose
for a ZIP nobody asked for, is withheld ("Only 2 left" at the reader's own store).
"""

import re
from collections.abc import Callable
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from hearth.offers.products.contracts import Card, Listing, ProductPage, SoldBy
from hearth.offers.products.rows import (
    PRICE_PIECE,
    absolute,
    after,
    condition_badge,
    list_price,
    listing,
    membership,
    shipping,
    stock,
    stock_where,
    struck,
    title,
)
from hearth.offers.products.store_state import bestbuy_offers, newegg_offers
from hearth.offers.products.text import amounts, money, split_price

CardParse = Callable[[ProductPage, int, Card], Listing | None]


def _first_price(texts: tuple[str, ...]) -> Decimal | None:
    return next((money(t) for t in texts if PRICE_PIECE.match(t)), None)


def _common(card: Card) -> dict[str, object]:
    return {
        "condition_text": condition_badge(card.texts),
        "stock": stock(card.texts),
        "stock_where": stock_where(card.texts),
        "shipping": shipping(card.texts),
        "membership": membership(card.texts),
        "list_price": list_price(card.texts),
    }


def bestbuy(page: ProductPage, index: int, card: Card) -> Listing | None:
    name, url = title(card), absolute(page, card.href, "bestbuy")
    price = _first_price(card.texts)
    if not name or not url or price is None:
        return None
    regular = after(card.texts, "Comp. Value") or after(card.texts, "Was ")
    label = "comp. value" if after(card.texts, "Comp. Value") else "was"
    sale = any(re.match(r"^Save \$", t) for t in card.texts)
    code = re.search(r"/product/[^/?#]+/([A-Z0-9]{10})", url)
    parts = urlsplit(url)
    params = parse_qs(parts.query, keep_blank_values=True)
    skus = {
        *params.get("skuId", ()),
        *params.get("sku", ()),
        *re.findall(r"/sku/(\d+)", parts.path),
    }
    selector = next(iter(skus), "") if len(skus) <= 1 and "" not in skus else None
    terms = (
        bestbuy_offers(page.state).get((code[1], selector))
        if code and selector is not None
        else None
    )
    seller, stated, unknown = terms or (None, None, False)
    merchant = _labelled(card.texts, "Sold by")
    visible: SoldBy | None = (
        ("store" if merchant.casefold() == "best buy" else "marketplace seller")
        if merchant
        else None
    )
    if visible and seller and seller != visible:
        stated = None
        if visible == "store":
            visible = seller = None
    row = listing(
        page,
        "bestbuy",
        "Best Buy",
        f"card {index}",
        title=name,
        price=price,
        url=url,
        regular=regular if regular and regular > price else None,
        regular_label=label if regular and regular > price else None,
        sale=sale,
        sold_by=visible or seller,
        item_id=url.rstrip("/").rsplit("/", 1)[-1],
        **_common(card),
    )
    if unknown and row.condition is None:
        return row.model_copy(update={"condition_text": "unrecognized condition"})
    if stated and (row.condition is None or stated != "new"):
        return row.model_copy(update={"condition": stated})
    return row


def _range(text: str) -> tuple[Decimal, bool] | None:
    found = amounts(text)
    if not found or not re.fullmatch(r"\$[\d,.]+(?: - \$[\d,.]+)?", text):
        return None
    return found[0], len(found) > 1


def target(page: ProductPage, index: int, card: Card) -> Listing | None:
    name, url = title(card), absolute(page, card.href, "target")
    priced = next((r for t in card.texts if (r := _range(t))), None)
    item = re.search(r"/A-(\d+)", card.href)
    if not name or not url or priced is None or item is None:
        return None
    price, spread = priced
    regular = None
    for i, text in enumerate(card.texts[:-1]):
        if text.casefold() == "reg" and (found := _range(card.texts[i + 1])):
            regular = found[0]
    byline = re.search(
        r"(?:^|\n)Sold (?:(?:&|and) shipped )?by[ \n]+([^\n]+)", "\n".join(card.texts), re.I
    )
    seller: SoldBy | None = None
    if byline:
        seller = "store" if byline[1].strip().casefold() == "target" else "marketplace seller"
    return listing(
        page,
        "target",
        "Target",
        f"card {index}",
        title=name,
        price=price,
        price_range=spread,
        url=url,
        regular=regular if regular and regular > price else None,
        regular_label="reg" if regular and regular > price else None,
        sale="Sale" in card.texts,
        sold_by=seller,
        item_id=item[1],
        **_common(card),
    )


def _split(texts: tuple[str, ...]) -> Decimal | None:
    for i, text in enumerate(texts):
        if text == "$" and (found := split_price(texts[i : i + 3])):
            return found
        if re.fullmatch(r"\$\d[\d,]*", text) and (found := split_price(texts[i : i + 2])):
            return found
    return _first_price(texts)


def newegg(page: ProductPage, index: int, card: Card) -> Listing | None:
    name, url = title(card), absolute(page, card.href, "newegg")
    price = _split(card.texts)
    if not name or not url or price is None:
        return None
    item = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    was = next((money(s) for t in card.texts if (s := struck(t))), None)
    ends = next(
        (m[1] for t in card.texts if (m := re.search(r"\bends (\d{1,2}/\d{1,2})", t))), None
    )
    sellers, new = newegg_offers(page.state)
    keys = parse_qs(urlsplit(url).query, keep_blank_values=True).get("Item", [item])
    key = keys[0] if len(keys) == 1 else ""
    row = listing(
        page,
        "newegg",
        "Newegg",
        f"card {index}",
        title=name,
        price=price,
        url=url,
        regular=was if was and was > price else None,
        regular_label="was" if was and was > price else None,
        sale=bool(ends) or bool(was and was > price),
        sale_end=ends,
        sold_by=sellers.get((key, name, price)),
        item_id=key or None,
        **_common(card),
    )
    if row.condition is None and (key, name, price) in new:
        return row.model_copy(update={"condition": "new"})
    return row


def _labelled(texts: tuple[str, ...], label: str) -> str | None:
    for i, text in enumerate(texts):
        if text.startswith(label):
            value = text.removeprefix(label).strip() or (texts[i + 1] if i + 1 < len(texts) else "")
            return value.strip() or None
    return None


def bhphoto(page: ProductPage, index: int, card: Card) -> Listing | None:
    name, url = title(card), absolute(page, card.href, "bhphoto")
    current = tuple(t for t in card.texts if not struck(t))
    price = _split(current)
    item = re.search(r"/c/product/(\d+)-", card.href)
    if not name or not url or price is None or item is None:
        return None
    was = next((money(s) for t in card.texts if (s := struck(t))), None)
    ids = tuple(
        (kind, value)
        for kind, label in (("mpn", "MFR #"), ("sku", "BH #"))
        if (value := _labelled(card.texts, label))
    )
    ends = _labelled(card.texts, "Offer ends")
    return listing(
        page,
        "bhphoto",
        "B&H Photo",
        f"card {index}",
        title=name,
        price=price,
        url=url,
        regular=was if was and was > price else None,
        regular_label="was" if was and was > price else None,
        sale=bool(was and was > price) or any("savings" in t.casefold() for t in card.texts),
        sale_end=ends if ends and re.search(r"\d", ends) else None,
        # B&H cards end with "Used from $163.95", another offer; the title states condition.
        item_id=item[1],
        ids=ids,
        **_common(card),
    )


def cards_parser(parse: CardParse) -> Callable[[ProductPage], tuple[Listing, ...]]:
    def rows(page: ProductPage) -> tuple[Listing, ...]:
        found: dict[str, Listing] = {}
        for index, card in enumerate(page.cards, start=1):
            row = parse(page, index, card)
            if row is not None and row.url not in found:
                found[row.url] = row
        return tuple(found.values())

    return rows
