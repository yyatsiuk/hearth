"""Shared pieces for turning one card or state item into a Listing."""

import re
from decimal import Decimal
from urllib.parse import urljoin, urlsplit

from hearth.engine.extract.place.own_words import OWN_STORE
from hearth.offers.cars.contracts import ReadTarget, Ref
from hearth.offers.products.contracts import Card, Listing, ProductPage
from hearth.offers.products.text import money
from hearth.offers.products.variants import condition

PRICE_PIECE = re.compile(r"^\$\d[\d,]*(?:\.\d{2})?$")
_STOCK = re.compile(
    r"^(?:in stock|out of stock|temporarily out of stock|sold out|coming soon|"
    r"pre-?order|back-?ordered|not available|unavailable|discontinued|no longer available|"
    r"this item is no longer available)\b",
    re.I,
)
_LEFT = re.compile(r"^only \d+ left\b", re.I)
# The store a stock line names: "Only 2 left at [the reader's own store is withheld]".
_AT = re.compile(r"\s+at\s+(?:\[|[A-Z]).*$")
_FREE = re.compile(r"\bfree (?:shipping|delivery)\b|^free$|^ships free\b", re.I)
_MEMBER = re.compile(r"\bmembers? (?:only|price)\b|\bwith (?:circle|walmart\+)\b", re.I)
_LIST = re.compile(r"\b(?:msrp|list price)\b", re.I)
_STRUCK = re.compile(r"^~~(.*)~~$")


def absolute(page: ProductPage, href: str, source: str) -> str | None:
    """The card's product link as a public HTTPS address without tracking parameters."""
    try:
        url = ReadTarget(source=source, url=urljoin(page.final_url, href), role="detail").url
        return url if urlsplit(url).hostname == urlsplit(page.final_url).hostname else None
    except ValueError:
        return None


def ref(page: ProductPage, source: str, locator: str) -> Ref:
    return Ref(source=source, url=page.url, read_at=page.fetched_at, locator=locator)


def title(card: Card) -> str | None:
    """The first full name the card gives its product; labels keep it when text is cut.

    The link's own name comes before an image description, which can be a long sentence
    about the picture ("A wall-mounted smart TV displaying a Roku interface", Target).
    """
    names = []
    for label in card.labels:
        text = " ".join(label.split())
        text = (
            text.removeprefix("Front. ").removesuffix(".") if text.startswith("Front. ") else text
        )
        cut = text.endswith(("…", "...")) or re.match(r"^\d|^Rating\b", text)
        # A link that wraps the whole card carries its price; that is not a name.
        if text and not cut and not re.search(r"\$\d", text):
            names.append(text)
    return next((n for n in names if len(n.split()) >= 3), names[0] if names else None)


def _stock_line(texts: tuple[str, ...]) -> tuple[int, str] | None:
    return next(((i, t) for i, t in enumerate(texts) if _STOCK.match(t) or _LEFT.match(t)), None)


_CONDITION_BADGE = re.compile(
    r"^(?:(?:item )?condition:\s*)?(?:(?:brand )?new|certified refurbished|refurbished|"
    r"renewed|restored|open[- ]box|used|pre[- ]owned)$",
    re.I,
)


def condition_badge(texts: tuple[str, ...]) -> str | None:
    for i, text in enumerate(texts):
        if re.fullmatch(r"(?:Item )?Condition: .{1,60}", text, re.I):
            return text
        if _CONDITION_BADGE.fullmatch(text) and not (
            i + 1 < len(texts) and texts[i + 1].casefold().startswith("from")
        ):
            return text
    return None


def stock(texts: tuple[str, ...]) -> str | None:
    found = _stock_line(texts)
    return _AT.sub("", found[1]) if found else None


def stock_where(texts: tuple[str, ...]) -> str | None:
    """That a stock line names a store ("Only 2 left" / "at Springfield Mall"), never which.

    The page chose that store for the reader, from the network address or the account, so
    the row says only that one was named (engine/extract/place/own.py).
    """
    found = _stock_line(texts)
    if found is None:
        return None
    index, text = found
    named = _AT.search(text) or (index + 1 < len(texts) and texts[index + 1].startswith("at "))
    return OWN_STORE if named else None


def shipping(texts: tuple[str, ...]) -> str | None:
    if any(_FREE.search(t) for t in texts):
        return "free shipping"
    return None


def membership(texts: tuple[str, ...]) -> str | None:
    return next((t for t in texts if _MEMBER.search(t)), None)


def list_price(texts: tuple[str, ...]) -> Decimal | None:
    for index, text in enumerate(texts):
        if _LIST.search(text):
            nearby = " ".join(texts[index : index + 2])
            return money(nearby)
    return None


def struck(text: str) -> str | None:
    match = _STRUCK.match(text)
    return match[1] if match else None


def after(texts: tuple[str, ...], label: str) -> Decimal | None:
    """The amount in or right after the piece that holds the label ("Comp. Value:")."""
    for index, text in enumerate(texts):
        if label.casefold() in text.casefold():
            return money(" ".join(texts[index : index + 2]))
    return None


def listing(page: ProductPage, source: str, store: str, locator: str, **fields: object) -> Listing:
    row = Listing.model_validate(
        {"source": source, "store": store, "ref": ref(page, source, locator), **fields}
    )
    if not row.via and not row.owner and not row.sale and not row.price_range:
        row = row.model_copy(update={"price_label": "listed price"})
    # A condition the card writes in words ("Refurbished", "Open Box") is a stated one.
    return row if row.condition else row.model_copy(update={"condition": condition(row)})
