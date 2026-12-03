"""Rows from a search page read through the user's browser.

The connected reader returns a catalog search as one line per result card, each built from
a single tile (engine/extract/product/listing.py): `- [title](product link) · price · rating ·
promise`. A rating and a delivery or pickup promise answer for the account's saved place,
so only the price and a free-shipping promise are kept; the page's location line is never
read.
"""

import re

from hearth.models import Document
from hearth.offers.products.contracts import Listing, ProductPage
from hearth.offers.products.owner import THROUGH
from hearth.offers.products.rows import listing, shipping
from hearth.offers.products.shops import Shop
from hearth.offers.products.text import amounts, money

_CARD = re.compile(r"^- \[(?P<title>(?:\\.|[^\]\\])+)\]\((?P<url>https://[^)\s]+)\)(?P<rest>.*)$")
_ESCAPE = re.compile(r"\\(.)")
# The card's price comes first; a promise ("FREE delivery on $35") is never the price.
_PROMISE = re.compile(r"deliver|ship|pick ?up|arriv|order|free|get it", re.I)


def _price(details: tuple[str, ...]) -> str | None:
    first = details[0] if details else ""
    return first if money(first) and not _PROMISE.search(first) else None


def owner_rows(shop: Shop, doc: Document) -> tuple[Listing, ...]:
    page = ProductPage(**doc.model_dump())
    found: dict[str, Listing] = {}
    for index, line in enumerate(doc.markdown.splitlines(), start=1):
        card = _CARD.match(line)
        if card is None or not shop.matches(card["url"]):
            continue
        details = tuple(d.strip() for d in card["rest"].split(" · ") if d.strip())
        price = _price(details)
        amount = money(price) if price else None
        if amount is None or card["url"] in found:
            continue
        found[card["url"]] = listing(
            page,
            shop.key,
            shop.name,
            f"card {index}, {THROUGH}",
            title=_ESCAPE.sub(r"\1", card["title"]),
            price=amount,
            price_range=bool(price and ("from" in price.casefold() or len(amounts(price)) > 1)),
            url=card["url"],
            shipping=shipping(details[1:]),
            item_id=card["url"].rstrip("/").rsplit("/", 1)[-1],
            owner=True,
        )
    return tuple(found.values())
