"""Move the linked, priced cards of a product's secondary grids after its own sections."""

import re
from collections.abc import Iterator
from dataclasses import replace
from itertools import groupby, pairwise
from typing import Literal
from urllib.parse import urlsplit

from hearth.engine.extract.page_completeness import visible
from hearth.engine.extract.product.data import product_data
from hearth.engine.extract.product.price import money
from hearth.engine.extract.product.text_price import amounts
from hearth.engine.extract.result_cards import CARD_ITEM
from hearth.engine.extract.structured_data import schema_types
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.engine.urls import clean_url

MAX_CARDS_SHOWN = 3
_HEADINGS = {"h2", "h3", "h4", "h5", "h6"}
_CONTAINERS = {"div", "section", "ul", "ol", "article", "aside", "main"}
_CARDS = {"a", "div", "section", "li", "article"}
_SKIP = {"table", "form", "nav", "header", "footer", "pre", "code"}


def _children(node: Node) -> list[Node]:
    return [n for n in node.children if n.tag != "#text" or n.text.strip()]


def _only_content(node: Node) -> Node:
    while node.tag in {"div", "span", "section"}:
        kids = _children(node)
        if len(kids) != 1:
            break
        node = kids[0]
    return node


def _heading_price(root: Node) -> bool:
    """A standalone amount immediately beside the sole title, outside links or controls."""
    headings = [n for n in visible(root) if n.tag == "h1" and text_content(n).strip()]
    if len(headings) != 1:
        return False
    for parent in walk(root):
        if parent.tag not in _CONTAINERS | {"body"}:
            continue
        kids = _children(parent)
        for left, right in pairwise(kids):
            if (
                _only_content(left) is headings[0]
                and right.rect is not None
                and not any(
                    n.tag in _SKIP | {"a", "button", "input", "select"} for n in walk(right)
                )
                and money(text_content(right))
            ):
                return True
    return False


def product_identity(snapshot: PageSnapshot) -> Literal["metadata", "heading"] | None:
    """Has a primary product identity or a price attached directly to its sole title."""
    # The identity reader rejects explicit lists, ambiguous products and editorial pages.
    # Its heading-only fallback supplies no identity: then the title must own the price.
    data = product_data(snapshot, known_product=True)
    if data is None:
        return None
    if data.sources[0][0] in {"page heading", "page title"}:
        return "heading" if not data.unused_reason and _heading_price(snapshot.root) else None
    return "metadata"


def _target(href: str, base: str, *, declared_product: bool) -> str:
    url = clean_url(href, base)
    if not url or href.startswith("#") or not url.startswith(("https://", "http://")):
        return ""
    dest, own = urlsplit(url), urlsplit(base)
    path, here = dest.path.strip("/").split("/"), own.path.strip("/").split("/")
    if dest.netloc == own.netloc and path == here:
        return ""  # Variants and tracking parameters on the same item are not other products.
    # Carrier fees and warranties are priced links too. Require either a declared Product
    # or a sibling on the same shop's item route (which can end in a slug and numeric ID).
    route = path[:-2] if len(path) > 2 and path[-1].isdecimal() else path[:-1]
    own_route = here[:-2] if len(here) > 2 and here[-1].isdecimal() else here[:-1]
    if not declared_product and (dest.netloc != own.netloc or not route or route != own_route):
        return ""
    return f"{dest.netloc}/{dest.path.strip('/')}"


def _card_key(node: Node, base: str) -> str:
    if node.tag not in _CARDS:
        return ""
    declared_product = bool(schema_types(node.attrs.get("itemtype", "").split()) & {"Product"})
    bound = CARD_ITEM in node.attrs
    targets: set[str] = set()
    pieces: list[str] = []
    for child in walk(node):
        if (
            child.tag == "h1"
            or child.tag in _SKIP
            or child.attrs.get("role") in {"radio", "option"}
            or "hasVariant" in child.attrs.get("itemprop", "").split()
        ):
            return ""
        href = child.attrs.get("href") if child.tag == "a" else child.attrs.get("data-href")
        if href and not (bound and targets):
            key = _target(href, base, declared_product=declared_product)
            if not key:
                return ""
            targets.add(key)
            if len(targets) > 1:
                return ""  # A slide containing multiple products is not a card.
        if child.text.strip():
            pieces.append(child.text.strip())
    if len(targets) == 1 and amounts(" ".join(pieces)):
        return targets.pop()
    return ""


# A pictured carousel need not expose a link. A recommendation heading distinguishes
# these cards from equally well illustrated, priced variants of the primary product.
_RELATED = re.compile(
    r"\b(?:recommendations?|(?:recommended|related|similar) (?:items|products)"
    r"|you may also like)\b",
    re.I,
)


def _pictured_name(card: Node) -> str:
    nodes = tuple(walk(card))
    images = [n for n in nodes if n.tag == "img"]
    if (
        card.tag not in _CARDS
        or len(images) != 1
        or any(
            n.tag in _SKIP | {"button", "input", "h1"}
            or n.attrs.get("role") in {"radio", "option"}
            or "hasVariant" in n.attrs.get("itemprop", "").split()
            for n in nodes
        )
    ):
        return ""
    name = " ".join(images[0].attrs.get("alt", "").casefold().split())
    labels = [" ".join(n.text.casefold().split()) for n in nodes if n.text.strip()]
    return name if name in labels and any(amounts(label) for label in labels) else ""


def _pictured_carousel(node: Node, parents: dict[int, Node]) -> tuple[Node, ...]:
    slides = _children(node)
    if len(slides) > 1 and slides[1].attrs.get("role") == "group" and _grid_title(slides[0]):
        slides = slides[1:]
    if not slides or not all(slide.attrs.get("role") == "group" for slide in slides):
        return ()
    heading = _heading_before(slides[0], parents)
    if heading is None or not _RELATED.search(text_content(heading)):
        return ()
    cards: list[Node] = []
    names: set[str] = set()
    for slide in slides:
        batch = _children(slide)
        if (
            len(batch) == 1
            and batch[0].tag == "div"
            and not batch[0].attrs.get("role")
            and "itemprop" not in batch[0].attrs
            and not _pictured_name(batch[0])
        ):
            batch = _children(batch[0])
        for card in batch:
            # An incomplete last slide pads its row with empty, unlabelled layout boxes.
            if (
                card.tag == "div"
                and not card.children
                and not any(card.attrs.get(k) for k in ("role", "title", "aria-label"))
            ):
                continue
            name = _pictured_name(card)
            if not name or name in names:
                return ()
            names.add(name)
            cards.append(card)
    return tuple(cards) if len(cards) >= 3 else ()


def _card_runs(node: Node, base: str, parents: dict[int, Node]) -> Iterator[tuple[Node, ...]]:
    """Contiguous same-tag, individually priced records with distinct destinations."""
    children = _children(node)
    if pictured := _pictured_carousel(node, parents):
        yield pictured
        return
    if node.tag not in _CONTAINERS or len(children) < 2:
        return
    for tag, group in groupby(children, key=lambda child: child.tag):
        peers = tuple(group)
        if tag not in _CARDS | {"ul", "ol"} or len(peers) < 2:
            continue
        # A carousel can split one grid across slides. No other text or controls may
        # share those slides, and every record must have a distinct product destination.
        batches = [_children(slide) for slide in peers]
        if tag in _CONTAINERS and all(batches) and any(len(batch) > 1 for batch in batches):
            tiles = tuple(tile for batch in batches for tile in batch)
            if len({tile.tag for tile in tiles}) == 1 and _distinct_cards(tiles, base):
                yield tiles
                continue
        if _distinct_cards(peers, base):
            yield peers


def _distinct_cards(peers: tuple[Node, ...], base: str) -> bool:
    if len(peers) < 3:
        return False
    keys = {_card_key(peer, base) for peer in peers}
    return "" not in keys and len(keys) == len(peers)


def _strip(node: Node, ids: set[int]) -> Node:
    return with_children(node, tuple(_strip(c, ids) for c in node.children if id(c) not in ids))


def _grid_title(node: Node) -> bool:
    headings = [n for n in walk(node) if n.tag in _HEADINGS]
    if len(headings) != 1 or not text_content(headings[0]).strip():
        return False
    # A heading can have decorative siblings. Any extra prose or interactive control
    # leaves this mixed block where it was, with its context intact.
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur is headings[0]:
            continue
        if cur.text.strip() or cur.tag in {"a", "form", "button", "input", "select"}:
            return False
        if cur.tag == "img" and (cur.attrs.get("alt") or cur.attrs.get("title")):
            return False
        stack.extend(cur.children)
    return True


def _heading_before(card: Node, parents: dict[int, Node]) -> Node | None:
    # Cross wrapper boundaries, but stop at the first actual sibling. Only take a heading,
    # never its neighbouring prose, specifications or controls.
    while (parent := parents.get(id(card))) is not None:
        siblings = _children(parent)
        index = next(i for i, c in enumerate(siblings) if c is card)
        for prev in reversed(siblings[:index]):
            if _grid_title(prev):
                return prev
            if text_content(prev).strip() or any(n.tag == "img" for n in walk(prev)):
                return None
        card = parent
    return None


def reorder_and_cap_product_grids(root: Node, base_url: str, *, declared: bool) -> Node:
    """Move only a titled group of other products on a confirmed single-product page."""
    parents = {id(child): parent for parent in walk(root) for child in parent.children}
    moved: list[Node] = []
    claimed: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if id(node) in claimed or node.tag in _SKIP:
            continue
        for cards in _card_runs(node, base_url, parents):
            heading = _heading_before(cards[0], parents)
            if heading is None or id(heading) in claimed or id(cards[0]) in claimed:
                continue
            claimed.update(id(c) for c in cards)
            claimed.add(id(heading))
            moved.append(heading)
            kept = cards[:MAX_CARDS_SHOWN]
            moved.append(Node("ul" if kept[0].tag == "li" else "div", children=kept))
            if count := len(cards) - len(kept):
                noun = "card" if count == 1 else "cards"
                note = f"{count} more product {noun} not shown."
                moved.append(Node("p", children=(Node("#text", text=note),)))
        stack.extend(reversed(node.children))
    if not moved:
        return root
    stripped = _strip(root, claimed)
    # A title and amount over a single catalogue grid can be a category and its price
    # filter. Without product metadata, require a separate detail section to stay behind.
    if not declared and not any(
        n.tag in _HEADINGS and text_content(n).strip() for n in walk(stripped)
    ):
        return root
    return replace(stripped, children=(*stripped.children, *moved))
