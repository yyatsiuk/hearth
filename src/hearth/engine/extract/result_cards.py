"""Keep the displayed fields of repeated, independently linked results together."""

import re
from collections import Counter
from dataclasses import dataclass, replace
from urllib.parse import parse_qs, urlsplit

from hearth.config.connected_browser.catalog import product_target, public_shop
from hearth.engine.extract.page_completeness import visible
from hearth.engine.extract.product.price import labelled_price, money, split_price
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk
from hearth.text.links import clean_url

_HEADING = re.compile(r"h[2-6]")
_STARS = re.compile(
    r"(?:rated \d(?:[.,]\d+)?\s+out of\s+5|"
    r"\d(?:[.,]\d+)?\s*(?:out of|/)\s*5\s+stars?)",
    re.I,
)
_COUNT = re.compile(r"[\d,.]+\s+(?:ratings?|reviews?)", re.I)
_COUNT_ONLY = re.compile(r"\(?[\d,.]+[KMB]?\)?", re.I)
_AMOUNT = re.compile(r"[$€£¥]\s*\d")
_CLOCK = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b")
_TIME = re.compile(r"\b\d{1,2}(?::[0-5]\d)?\s*(?:a\.?m\.?|p\.?m\.?|[ap](?=\s|$))\b", re.I)
_DAY = re.compile(r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b", re.I)
_SPONSOR = re.compile(r"sponsored(?:\s+(?:ad|listing|result))?|ad|promoted", re.I)
_RESULT_MARK = re.compile(
    r"(?:result|product|provider|property|place|movie)[-_ ]?(?:card|tile|item)|search-result", re.I
)
_RECORDS = {"article", "div", "li", "section"}
_LISTS = {"ul", "ol"}
_SCOPE = {"aside", "footer", "head", "nav", "svg", "pre", "code", "table", "figure", "form"}
_AUX_LINK = re.compile(
    r"^(?:watch trailer|view (?:details|map)|learn more|read more|add to cart|compare)$", re.I
)
CARD_LIST = "data-hearth-result-list"
CARD_ITEM = "data-hearth-result-item"


def _label(node: Node) -> str:
    return " ".join(text_content(node).split())


def rating_label(node: Node) -> str:
    label = " ".join(node.attrs.get("aria-label", node.attrs.get("title", "")).split())
    if match := _STARS.match(label):
        count = _COUNT.search(label, match.end())
        return match[0] + (f", {count[0]}" if count else "")
    if _COUNT.fullmatch(label):
        return label
    return ""


def display_value(node: Node, schedule: str, *, in_link: bool) -> Node | None:
    """Materialize a displayed split price or labelled graphical rating before pruning."""
    if schedule:
        return replace(
            node,
            tag="span" if in_link else "p",
            text="",
            children=(Node("#text", text=schedule, rect=node.rect),),
        )
    # Listing prices can be a block-level highlight followed by another highlight for
    # availability (the rental panel). Keep the price's line boundary in Markdown.
    if (
        node.tag == "mark"
        and node.rect
        and {"price", "prices"}.intersection(node.attrs.get("class", "").split())
        and all(money(part) for part in re.split(r"\s+[-\u2013]\s+", _label(node)))
    ):
        return replace(node, tag="p")
    if not node.rect or not node.rect.width or node.tag not in {"a", "i", "span", "div", "img"}:
        return None
    value = rating_label(node)
    if value:
        original = " ".join(n.text.strip() for n in visible(node) if n.tag == "#text").strip()
        if original and not (
            _COUNT_ONLY.fullmatch(original)
            or _STARS.fullmatch(original)
            or _COUNT.fullmatch(original)
            or original == value
        ):
            return None
    if not value and (price := split_price(node)):
        value = price.text
    if not value:
        value = labelled_price(node)
    if not value:
        return None
    return replace(
        node,
        tag="a" if node.tag == "a" else "span",
        text="",
        children=(Node("#text", text=value, rect=node.rect),),
    )


def schedule_label(node: Node, in_link: bool) -> str:
    """Showtimes may be written in ticket buttons, store hours in day tabs."""
    if node.tag != "button" or not node.rect:
        return ""
    label = " ".join(n.text.strip() for n in visible(node) if n.tag == "#text" and n.text.strip())
    if in_link and _TIME.fullmatch(label):
        return label
    if (
        node.attrs.get("role") == "tab"
        and _DAY.match(label)
        and (_TIME.search(label) or label.lower().endswith(" closed"))
    ):
        return label
    # A selectable fare can carry the price and departure in the button's own label.
    if _AMOUNT.search(label) and _CLOCK.search(label):
        return re.sub(r"([$€£¥])\s+(?=\d)", r"\1", label)
    return ""


@dataclass(frozen=True)
class _Card:
    node: Node
    anchor: Node
    name: str
    url: str


def _name(anchor: Node) -> str:
    name = _label(anchor)
    if (
        not (2 <= len(name) <= 400)
        or not any(ch.isalpha() for ch in name)
        or _STARS.match(name)
        or _COUNT.fullmatch(name)
        or _AUX_LINK.fullmatch(name)
        or _TIME.fullmatch(name)
        or _SPONSOR.fullmatch(name)
    ):
        return ""
    return name


def _link(href: str, base: str) -> str | None:
    url = clean_url(href, base) if href else None
    if not url or public_shop(url) != "amazon":
        return url
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if parts.path == "/sspa/click":
        # The sponsored card contains the product path in its click URL. Use the
        # embedded same-origin product link without visiting the tracking redirect.
        targets = parse_qs(parts.query).get("url", [])
        if len(targets) == 1 and targets[0].startswith("/") and not targets[0].startswith("//"):
            target = clean_url(targets[0], origin)
            return (target and product_target(origin, "amazon", target)) or url
    return product_target(origin, "amazon", url) or url


def _anchors(nodes: tuple[Node, ...], base: str) -> list[tuple[Node, str, str]]:
    links = []
    for node in nodes:
        if node.tag == "a" and (name := _name(node)):
            href = node.attrs.get("href", "")
            if href and not href.startswith("#") and (url := _link(href, base)):
                links.append((node, name, url))
    return links


def _entry(node: Node, base: str) -> _Card | None:
    if node.tag not in _RECORDS or node.frame_url or not node.rect:
        return None
    text = _label(node)
    if not (8 <= len(text) <= 3_000):
        return None
    nodes = tuple(walk(node))
    if not (
        _AMOUNT.search(text)
        or _STARS.search(text)
        or (_TIME.search(text) and any(n.tag == "a" for n in nodes))
        or any(n.tag == "address" or n.attrs.get("itemprop") == "address" for n in nodes)
    ):
        return None
    links = _anchors(nodes, base)
    if not links:
        return None
    headings = [n for n in nodes if _HEADING.fullmatch(n.tag) or n.attrs.get("itemprop") == "name"]
    heading_links = {id(n) for heading in headings for n in walk(heading) if n.tag == "a"}
    heading_ancestors = {
        id(n) for n, _, _ in links if any(_HEADING.fullmatch(c.tag) for c in walk(n))
    }
    preferred = [
        link for link in links if id(link[0]) in heading_links or id(link[0]) in heading_ancestors
    ]
    choices = preferred or links
    if len({url for _, _, url in choices}) != 1:
        return None
    anchor, name, url = choices[0]
    return _Card(node, anchor, name, url)


def _shape(node: Node) -> set[str]:
    if node.tag in {"li", "article"} or node.attrs.get("role") == "listitem":
        return {node.tag}
    if "data-item-id" in node.attrs or "data-result-id" in node.attrs:
        return {f"{node.tag}:identified-item"}
    classes = node.attrs.get("class", "").split()
    return {
        f"{node.tag}:{name}"
        for name in classes
        if _RESULT_MARK.search(name) or (len(name) >= 8 and "-" not in name)
    } | {
        f"{node.tag}:{node.attrs[key]}"
        for key in ("data-component-type", "data-testid", "data-test", "data-test-id")
        if _RESULT_MARK.search(node.attrs.get(key, ""))
    }


def _tail(node: Node, card: _Card, base: str, images: bool) -> Node | None:
    if node is card.anchor or (node.tag == "#text" and _SPONSOR.fullmatch(node.text.strip())):
        return None
    if node.tag == "a" and _link(node.attrs.get("href", ""), base) == card.url:
        if money(_label(node)):
            return replace(node, tag="span", attrs={})
        if not images and not _label(node):
            alts = [n.attrs.get("alt", "") for n in walk(node) if n.tag == "img"]
            if alts and all(_duplicate_alt(alt, card.name) for alt in alts):
                return None
    children = tuple(
        c for raw in node.children if (c := _tail(raw, card, base, images)) is not None
    )
    if _HEADING.fullmatch(node.tag) and not any(_label(c) for c in children) and not node.text:
        return None
    return with_children(node, children)


def _duplicate_alt(alt: str, title: str) -> bool:
    text = " ".join(alt.lower().removeprefix("sponsored ad - ").rstrip(".…").split())
    name = title.lower()
    return bool(text and (name.startswith(text) or text.startswith(name)))


def _row(card: _Card, base: str, images: bool) -> Node:
    original = card.node
    anchor = Node(
        "a",
        rect=original.rect,
        attrs={"href": card.url},
        children=(Node("#text", text=card.name, rect=original.rect),),
    )
    labelled = any(_SPONSOR.fullmatch(n.text.strip()) for n in walk(original) if n.tag == "#text")
    title = (
        (anchor, Node("#text", text=" · Sponsored", rect=original.rect)) if labelled else (anchor,)
    )
    details = tuple(
        c for raw in original.children if (c := _tail(raw, card, base, images)) is not None
    )
    return replace(
        original,
        tag="li",
        attrs={**original.attrs, CARD_ITEM: "true"},
        children=(Node("p", children=title), *details),
    )


def _runs(root: Node, cards: dict[int, _Card], base: str, images: bool) -> Node:
    if root.tag in _LISTS and all(c.tag == "li" or not _label(c) for c in root.children):
        return with_children(
            root,
            tuple(
                _row(cards[id(node)], base, images) if id(node) in cards else node
                for node in root.children
            ),
        )
    children: list[Node] = []
    rows: list[Node] = []
    for child in root.children:
        if id(child) in cards:
            rows.append(_row(cards[id(child)], base, images))
        elif child.tag != "#text" or child.text.strip():
            if rows:
                children.append(Node("ul", attrs={CARD_LIST: "true"}, children=tuple(rows)))
                rows.clear()
            children.append(child)
    if rows:
        children.append(Node("ul", attrs={CARD_LIST: "true"}, children=tuple(rows)))
    result = with_children(root, tuple(children))
    return replace(result, tag="div") if root.tag in _LISTS else result


def bind_result_cards(root: Node, base: str, images: bool = False) -> Node:
    if root.tag in _SCOPE or root.frame_url or not root.children:
        return root
    root = with_children(
        root, tuple(bind_result_cards(child, base, images) for child in root.children)
    )
    # Same-shaped adjacent records are the comparison unit. Each needs its own link and
    # visible facts. Two named list items suffice; loose divs need a repeated shape.
    shaped = [(child, _shape(child)) for child in root.children if child.tag in _RECORDS]
    if not shaped:
        return root
    repeats = Counter(shape for _, shapes in shaped for shape in shapes)
    threshold = 2 if root.tag in _LISTS or root.attrs.get("role") in {"list", "grid"} else 3
    cards = [
        card
        for node, shapes in shaped
        if any(repeats[s] >= threshold for s in shapes) and (card := _entry(node, base))
    ]
    if len({card.url for card in cards}) < threshold:
        return root
    return _runs(root, {id(card.node): card for card in cards}, base, images)
