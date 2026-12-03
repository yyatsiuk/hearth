"""A price the page's text shows for its item, when the item's product data has none.

docs/DESIGN.md section 5, Product pages. The product facts said "No identifiable price on
this page" while the text under them showed it (2026-11-30): Manufactum's "69,50 €" under
the pen's heading, japan-messer-shop's "386,00 EUR" in the buy form beside its heading.
Neither price is in the data, and both are written as Europe writes amounts, which the
labelled-price reader (product_price.py) does not take.

The item's own block is the text after its main heading, up to the next heading of the
first two levels and within a few hundred characters: the name, the variant, the price,
the stock line. Links, struck prices, page chrome and related-item lists are not read.
When that block shows exactly one amount (zero and shipping costs aside), it is the price,
printed as the page wrote it, with its unit or qualifier ("/пог.м", "ab"). Two different
amounts (a sale and a regular price, a base price per kilogram) are not chosen between.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node

_ISO = (
    r"EUR|USD|GBP|PLN|UAH|JPY|CHF|CZK|SEK|NOK|DKK|HUF|RON|BGN|BRL|CAD|AUD|NZD|CNY|HKD|SGD"
    r"|INR|KRW|TRY|MXN|ZAR|ILS|RUB"
)
_BEFORE = rf"(?:R\$|[ACHNSU]{{1,2}}\$|[$€£¥₴₽₹₩₺]|zł|\b(?:{_ISO})\b)"
_AFTER = rf"(?:[$€£¥₴₽₹₩₺円元]|zł|Kč|kr\b|грн\.?|руб\.?|lei\b|Ft\b|\b(?:{_ISO})\b)"  # noqa: RUF001
# Thousands grouped by a space, a dot, a comma or an apostrophe; decimals by a dot or comma.
_NUMBER = r"\d{1,3}(?:[ \u00a0\u202f.,']\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
# A unit may carry its quantity: "/пог.м", "/ 100 g", "per 100g".
_PER = r"(?:\d+\s?)?[^\s\d,;()][^\s,;()]{0,11}"
_UNIT = rf"(?:\s?/\s?{_PER}|\s(?:per|pro|je|za|за|par|por)\s{_PER}|\s?[〜~])?"
_MONEY = re.compile(
    rf"(?<![\w.,])(?:{_BEFORE}\s?(?P<a>{_NUMBER})|(?P<b>{_NUMBER})\s?{_AFTER})(?P<unit>{_UNIT})"
)
# A word before the amount that makes it a lowest price, as the page writes it.
_FROM = re.compile(r"(?:from|starting at|ab|à partir de|dès|desde|vanaf|od|від|от)", re.I)
# Text this short is the price's own element ("ab 12,90 €", "3 235 грн/м"); it is printed
# whole, so its qualifier stays in whatever language it is written.
_OWN_TEXT = 40
# The item's block: about a product card's worth of text after the main heading.
_BLOCK_CHARS = 600
_INLINE = frozenset(
    {"#text", "span", "b", "strong", "i", "em", "small", "sup", "sub", "bdi", "font", "mark"}
)
# Not the item's price: links (other items), struck prices, page chrome, embedded frames.
_SKIP = frozenset(
    {"a", "s", "del", "strike", "nav", "header", "footer", "aside", "script", "style"}
    | {"template", "iframe", "noscript", "button", "select", "option"}
)
_SECONDARY = re.compile(
    r"(?:^|[-_\s])(?:related|recommendations?|recommended|upsells?|cross-sells?|carousel"
    r"|also[-_]?(?:bought|viewed)|similar)(?:$|[-_\s])",
    re.IGNORECASE,
)
_SHIPPING = re.compile(
    r"versand|shipping|delivery|lieferung|wysy[łl]k|dostaw|доставк|frete|env[ií]o|livraison"
    r"|spedizion|postage|porto|送料",
    re.IGNORECASE,
)
# A section heading ends the item's block; a smaller heading can label a choice ("Colour").
_STOP = frozenset({"h1", "h2"})


@dataclass(frozen=True, slots=True)
class Amount:
    shown: str  # as printed on the page, with its unit or qualifier
    key: str  # the amount's digits, for telling two amounts apart


def amounts(text: str) -> list[Amount]:
    """Every non-zero amount of money in a piece of text."""
    collapsed = " ".join(text.split())
    # Zero is an empty cart, a free extra or a template's 0,00, never an item's price.
    found = [
        match
        for match in _MONEY.finditer(collapsed)
        if any(c in "123456789" for c in match["a"] or match["b"])
    ]
    whole = len(found) == 1 and len(collapsed) <= _OWN_TEXT
    return [
        Amount(
            collapsed if whole else match[0].strip(), re.sub(r"\D", "", match["a"] or match["b"])
        )
        for match in found
    ]


def shows_price(text: str) -> bool:
    """Whether a reading's text shows any amount of money."""
    return any(amounts(line) for line in text.splitlines())


def _hidden(node: Node) -> bool:
    return (
        node.tag in _SKIP
        or node.frame_url is not None
        # A price drawn twice keeps its accessible copy (product_price.without_duplicate_prices).
        or node.attrs.get("aria-hidden", "").lower() == "true"
        or node.styles.get("visibility") == "hidden"
        or node.styles.get("opacity") == "0"
        or _SECONDARY.search(" ".join(node.attrs.get(k, "") for k in ("class", "id"))) is not None
    )


def _inline(node: Node) -> bool:
    stack = [node]
    while stack:
        item = stack.pop()
        if item.tag not in _INLINE:
            return False
        stack.extend(item.children)
    return True


def _pieces(root: Node, heading: Node) -> Iterator[str]:
    """The shown text after the heading in document order, one element's text at a time.

    Inline runs come whole, so an amount split across spans is one piece. Ends at the next
    heading of the first two levels.
    """
    started = False
    stack = [root]
    while stack:
        node = stack.pop()
        if node is heading:
            started = True
            continue
        if _hidden(node):
            continue
        if started and node.tag in _STOP and node.rect is not None:
            return
        if node.tag != "#text" and node.rect is not None and _inline(node):
            if started:
                yield "".join(n.text for n in _texts(node))
            continue
        if node.tag == "#text":
            if started and node.rect is not None:
                yield node.text
            continue
        stack.extend(reversed(node.children))


def _texts(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        item = stack.pop()
        if item.tag == "#text" and item.rect is not None:
            yield item
        stack.extend(reversed(item.children))


def main_heading(root: Node, named: tuple[Node, ...]) -> Node | None:
    """The heading the product data matched, else the page's only shown h1."""
    if named:
        return named[0]
    shown = [n for n in _elements(root) if n.tag == "h1" and n.rect is not None]
    return shown[0] if len(shown) == 1 else None


def _elements(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def item_price(root: Node, heading: Node | None) -> str | None:
    """The one amount shown in the item's own block, as printed; None when not exactly one."""
    if heading is None:
        return None
    found: dict[str, str] = {}
    read = 0
    for piece in _pieces(root, heading):
        text = " ".join(piece.split())
        if not text:
            continue
        read += len(text)
        if read > _BLOCK_CHARS:
            break
        if _SHIPPING.search(text):
            continue
        for amount in amounts(text):
            found.setdefault(amount.key, amount.shown)
    return next(iter(found.values())) if len(found) == 1 else None


def _value(number: str) -> Decimal | None:
    """The amount's value: "3 235" is 3235, "12,90" is 12.90, "1.299,00" is 1299.00."""
    cents = re.search(r"[.,](\d{1,2})$", number)
    digits = re.sub(r"\D", "", number[: cents.start()] if cents else number)
    if not digits:
        return None
    return Decimal(f"{digits}.{cents[1]}" if cents else digits)


def declared_unit(root: Node, heading: Node | None, number: Decimal) -> tuple[str, str] | None:
    """The word before and the unit after the declared amount in the item's own block.

    Only text adjacent to the same amount: ("", "/пог.м") for "3 235 грн/пог.м", ("ab", "")
    for "ab 12,90 €". None when the block shows the amount bare, or with two different
    qualifiers, or not at all.
    """
    if heading is None:
        return None
    found: set[tuple[str, str]] = set()
    read = 0
    for piece in _pieces(root, heading):
        text = " ".join(piece.split())
        if not text:
            continue
        read += len(text)
        if read > _BLOCK_CHARS:
            break
        if _SHIPPING.search(text):
            continue
        for match in _MONEY.finditer(text):
            if _value(match["a"] or match["b"]) != number:
                continue
            before = text[: match.start()].strip()
            found.add((before if _FROM.fullmatch(before) else "", match["unit"].strip()))
    return found.pop() if len(found) == 1 and found != {("", "")} else None
