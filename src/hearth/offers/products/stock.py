"""Report stock statements only for the matching product on that store's own card."""

import re

from hearth.offers.products.contracts import Listing, ProductIdentity, ProductPage
from hearth.offers.products.identity import classify
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.rows import condition_badge, stock_where, title
from hearth.offers.products.variants import condition, missing_feature, variant

_WITHDRAWN = re.compile(
    r"\b(?:discontinued|no longer (?:sold|available)(?: in new condition)?)\b", re.I
)
_UNAVAILABLE = re.compile(
    r"\b(?:currently unavailable|temporarily out of stock|out of stock|sold out|"
    r"unavailable|not available)\b",
    re.I,
)


def unavailable(text: str | None) -> str | None:
    if not text:
        return None
    # A pickup option or a sold-out alternative colour says nothing about this offer.
    value = text.strip().rstrip(".")
    value = re.sub(r"^(?:this (?:item|product) is |availability: )", "", value, flags=re.I)
    if conflict := re.fullmatch(
        r'In stock in the page data; "([^"]+)" in the page text', value, re.I
    ):
        value = conflict[1]
    match = _WITHDRAWN.fullmatch(value) or _UNAVAILABLE.fullmatch(value)
    return match[0].casefold() if match else None


def unpriced_reason(row: Listing) -> str | None:
    if row.price_range:
        return "price ranges without a selected-item price"
    return None if row.stock_where else unavailable(row.stock)


def stock_reasons(q: ProductQuery, page: ProductPage) -> tuple[str, ...]:
    reasons = set()
    for card in page.cards:
        name = title(card)
        states = {state for text in card.texts if (state := unavailable(text))}
        if not name or not states or stock_where(card.texts):
            continue
        item = ProductIdentity(title=name, condition_text=condition_badge(card.texts))
        if classify(q, item)[0] != "match" or missing_feature(q, item, variant(q, item)):
            continue
        if (condition(item) in {"used", "refurbished", "open box"}) == (q.market == "used"):
            reasons.update(states)
    return tuple(sorted(reasons))
