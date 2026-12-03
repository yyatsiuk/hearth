"""Read a current price in the product's own heading section, for comparison with offers."""

import re
from dataclasses import dataclass
from decimal import Decimal

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk

_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_MONEY = re.compile(rf"(?:([$€£¥]|[A-Z]{{3}})\s*({_NUMBER})|({_NUMBER})\s*([€£¥]|[A-Z]{{3}}))")
_LABEL = re.compile(r"(?:sale|current) price|price", re.I)
_PRICE_PART = re.compile(r"(?:^|[-_])price[-_](symbol|whole|fraction)$", re.I)
_PRICE_MODULE = re.compile(r"product[-_]?detail[-_]?price", re.I)
_LABELLED_AMOUNT = re.compile(
    rf"current price(?:\s+now)?\s+([$£€]{_NUMBER})(?:,\s*was\s+([$£€]{_NUMBER}))?", re.I
)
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


def declared_money(text: str) -> Price | None:
    """An offer may state an amount without identifying the currency."""
    if len(text) <= 40 and re.fullmatch(_NUMBER, text):
        return Price(text, Decimal(text.replace(",", "")), "")
    return money(text)


def different(left: Price, right: Price) -> bool:
    # A currency symbol can be shared by countries. Compare ISO currencies when stated.
    codes = {"€": "EUR", "£": "GBP"}
    one, two = (codes.get(p.currency, p.currency) for p in (left, right))
    return left.number != right.number or (len(one) == len(two) == 3 and one != two)


def _price_fragments(nodes: list[Node], *, accessible: bool = False) -> list[str]:
    parts: list[str] = []
    size = 0
    for node in nodes:
        for child in walk(node):
            if child.tag not in {
                "#text",
                "span",
                "div",
                "bdi",
                "b",
                "i",
                "em",
                "strong",
                "small",
                "sup",
            } or (accessible and child.attrs.get("aria-hidden", "").lower() == "true"):
                return []
            if text := child.text.strip():
                size += len(text)
                if size > 80:  # money() only accepts bounded, standalone amounts.
                    return []
                parts.append(text)
    return parts


def _repeats_price(neighbor: Node, fragments: list[str]) -> bool:
    label = "".join(_price_fragments([neighbor], accessible=True))
    if not money(label):
        return False
    if label == "".join(fragments):
        return True
    # CSS can supply the decimal point between separately drawn major and minor units.
    major, dot, minor = label.rpartition(".")
    return bool(dot and fragments[-1] == minor and "".join(fragments[:-1]) == major)


def without_duplicate_prices(children: list[Node]) -> list[Node]:
    """Keep the accessible amount when adjacent aria-hidden siblings draw the same price."""
    if not any(c.attrs.get("aria-hidden", "").lower() == "true" for c in children):
        return children
    siblings = [(i, c) for i, c in enumerate(children) if c.tag != "#text" or c.text.strip()]
    drop: set[int] = set()
    start = 0
    while start < len(siblings):
        end = start
        while (
            end < len(siblings) and siblings[end][1].attrs.get("aria-hidden", "").lower() == "true"
        ):
            end += 1
        if end > start:
            run = siblings[start:end]
            parts = _price_fragments([node for _, node in run])
            if parts and any(
                _repeats_price(siblings[n][1], parts)
                for n in (start - 1, end)
                if 0 <= n < len(siblings)
            ):
                drop.update(i for i, _ in run)
        start = end + 1
    return [c for i, c in enumerate(children) if i not in drop]


def split_price(node: Node) -> Price | None:
    """Use explicitly marked currency, major and minor units from one displayed amount."""
    if not (
        node.rect is not None
        and node.tag in {"span", "div"}
        and re.search(r"(?:^|[-_\s])price(?:$|\s)", node.attrs.get("class", ""), re.I)
    ):
        return None
    parts = {}
    for child in _shown_text_elements(node):
        for name in child.attrs.get("class", "").split():
            if match := _PRICE_PART.search(name):
                if match[1] in parts:
                    return None
                parts[match[1]] = text_content(child).strip()
    whole, cents = parts.get("whole", "").rstrip(".,"), parts.get("fraction", "")
    symbol = parts.get("symbol", "")
    if not (re.fullmatch(r"\d{2}", cents) and symbol in {"$", "£"} and whole):
        return None
    inferred = money(f"{symbol}{whole}.{cents}")
    if inferred is not None:
        # When the page supplies the exact written amount, preserve its formatting.
        for child in walk(node):
            text = child.text if child.tag == "#text" else child.attrs.get("aria-label", "")
            if (label := money(text)) and not different(inferred, label):
                return label
    return inferred


def _module_price(node: Node) -> Price | None:
    # A dedicated product price component can put a sale price immediately before a
    # regular-price label (Target). A second unlabelled amount is ambiguous.
    if not node.rect or not any(
        _PRICE_MODULE.search(node.attrs.get(key, ""))
        for key in ("data-module-type", "data-test", "data-testid")
    ):
        return None
    displayed = " ".join(n.text.strip() for n in _shown_text(node))
    if amount := money(displayed):
        return amount
    match = re.match(r"^([$£€¥]" + _NUMBER + r")\s+reg(?:ular)?\b", displayed, re.I)
    return money(match[1]) if match else None


def labelled_price(node: Node) -> str:
    """Prefer the card's accessible amount when it agrees with its split visible digits."""
    if not any(
        node.attrs.get(key) in {"product-price", "current-price", "price"}
        for key in ("data-automation-id", "data-testid", "data-test", "itemprop")
    ):
        return ""
    parts = [n.text.strip() for n in _shown_text(node) if n.text.strip()]
    witnesses = [(part, match) for part in parts if (match := _LABELLED_AMOUNT.fullmatch(part))]
    if len(witnesses) != 1:
        return ""
    text, match = witnesses[0]
    visible_parts = "".join(p for p in parts if p != text)
    current, prior = match.groups()
    if current.replace(".", "") not in visible_parts:
        return ""
    return f"{current} · Was {prior}" if prior else current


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
            if price := _module_price(node):
                result.add(price)
            attrs = node.attrs
            price_tag = (
                attrs.get("itemprop") == "price"
                or "price" in attrs.get("class", "").lower().split()
            )
            if price_tag and node.rect:
                # WooCommerce splits the currency and amount across inline nodes.
                shown = "".join(n.text for n in _shown_text(node))
                if found := split_price(node) or money(shown):
                    result.add(found)
            in_price |= price_tag
            if node.tag == "#text" and node.rect and (text := node.text.strip()):
                if (labelled or in_price) and (found := money(text)):
                    result.add(found)
                labelled = _LABEL.fullmatch(text.rstrip(":")) is not None
        stack.extend((child, in_price) for child in reversed(node.children))
    return next(iter(result)) if len(result) == 1 else None


# A shop's buy box can come before the item's heading: Newegg draws its right column first
# (2026-11-26), so the heading section holds no price. Only the current-price element of
# the page's own product price box counts; other sellers and related items do not.
_BUY_BOX = re.compile(
    r"(?:^|[-_\s])(?:product[-_]{0,2}(?:buy[-_]?box|price|pricing)|buy[-_]?box)", re.I
)
_CURRENT = re.compile(
    r"(?:^|[-_\s])(?:price[-_]?(?:current|now|sale|main)|(?:current|sale|main)[-_]?price)", re.I
)
_OTHER_OFFERS = re.compile(r"(?:^|[-_\s])(?:sellers?|offers?|bundles?)(?:$|[-_\s])", re.I)


def _marks(node: Node) -> str:
    return " ".join(node.attrs.get(k, "") for k in ("class", "id", "data-testid"))


def buy_box_price(root: Node) -> Price | None:
    """The one current price shown in the page's product price or buy box, anywhere."""
    found: set[Price] = set()
    stack = [(root, False)]
    while stack:
        node, boxed = stack.pop()
        marks = _marks(node)
        if (
            node.tag in _SKIP
            or node.frame_url
            or node.styles.get("visibility") == "hidden"
            or node.styles.get("opacity") == "0"
            or _SECONDARY.search(marks)
            or (boxed and _OTHER_OFFERS.search(marks))
        ):
            continue
        if boxed and node.rect and _CURRENT.search(node.attrs.get("class", "")):
            shown = "".join(n.text for n in _shown_text(node)).strip()
            if price := money(shown):
                found.add(price)
                continue
        boxed = boxed or bool(_BUY_BOX.search(marks))
        stack.extend((child, boxed) for child in reversed(node.children))
    return next(iter(found)) if len(found) == 1 else None


def _shown_text_elements(node: Node) -> list[Node]:
    result: list[Node] = []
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
        result.append(child)
        stack.extend(reversed(child.children))
    return result


def _shown_text(node: Node) -> list[Node]:
    return [child for child in _shown_text_elements(node) if child.tag == "#text"]
