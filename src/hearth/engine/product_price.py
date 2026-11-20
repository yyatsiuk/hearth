"""Read a current price in the product's own heading section, for comparison with offers."""

import re
from dataclasses import dataclass
from decimal import Decimal

from hearth.engine.snapshot import Node

_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_MONEY = re.compile(rf"(?:([$€£¥]|[A-Z]{{3}})\s*({_NUMBER})|({_NUMBER})\s*([€£¥]|[A-Z]{{3}}))")
_LABEL = re.compile(r"(?:sale|current) price|price", re.I)
_SKIP = {
    "a",
    "aside",
    "nav",
    "footer",
    "header",
    "s",
    "del",
    "script",
    "style",
    "template",
    "iframe",
}

# Prices in a neighbouring card can appear before the next heading.
_SECONDARY = re.compile(
    r"(?:^|[-_\s])(?:related|recommendations?|recommended|upsells?|cross-sells?|carousel)(?:$|[-_\s])",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Price:
    text: str
    number: Decimal
    currency: str


def money(text: str) -> Price | None:
    if len(text) > 80:
        return None
    m = _MONEY.fullmatch(text.strip())
    if not m:
        return None
    currency = m[1] or m[4]
    number = (m[2] or m[3]).replace(",", "")
    return Price(text.strip(), Decimal(number), currency)


def different(left: Price, right: Price) -> bool:
    # A currency symbol can be shared by countries. Compare ISO currencies when stated.
    codes = {"€": "EUR", "£": "GBP"}
    one, two = (codes.get(p.currency, p.currency) for p in (left, right))
    return left.number != right.number or (len(one) == len(two) == 3 and one != two)


def visible_price(root: Node, headings: tuple[Node, ...]) -> Price | None:
    """Only a labelled price beside the item, before recommendations or another heading."""
    targets = {id(n) for n in headings}
    if not targets:
        return None
    result: set[Price] = set()
    active = labelled = False
    stack = [(root, False)]
    while stack:
        node, in_price = stack.pop()
        if (
            node.tag in _SKIP
            or node.frame_url
            or node.styles.get("visibility") == "hidden"
            or node.styles.get("opacity") == "0"
        ):
            continue
        if active and _SECONDARY.search(
            " ".join(node.attrs.get(k, "") for k in ("class", "id", "data-testid"))
        ):
            continue
        if node.tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and node.rect:
            active, labelled = id(node) in targets, False
        if active:
            attrs = node.attrs
            price_tag = (
                attrs.get("itemprop") == "price"
                or "price" in attrs.get("class", "").lower().split()
            )
            if price_tag and node.rect:
                # WooCommerce splits the currency and amount across inline nodes.
                shown = "".join(n.text for n in _shown_text(node))
                if found := money(shown):
                    result.add(found)
            in_price |= price_tag
            if node.tag == "#text" and node.rect and (text := node.text.strip()):
                if (labelled or in_price) and (found := money(text)):
                    result.add(found)
                labelled = _LABEL.fullmatch(text.rstrip(":")) is not None
        stack.extend((child, in_price) for child in reversed(node.children))
    return next(iter(result)) if len(result) == 1 else None


def _shown_text(node: Node) -> list[Node]:
    result = []
    stack = [node]
    while stack:
        child = stack.pop()
        if (
            child.tag in _SKIP
            or not child.rect
            or child.styles.get("visibility") == "hidden"
            or child.styles.get("opacity") == "0"
        ):
            continue
        if child.tag == "#text":
            result.append(child)
        stack.extend(reversed(child.children))
    return result
