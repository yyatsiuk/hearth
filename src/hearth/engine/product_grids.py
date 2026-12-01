"""Move other-product card grids after a product's own sections and cap them to three cards.

On a page that has its own product (a Product metadata record, or its own heading with an
unlinked price outside card grids), carousels and recommendation grids linking to other
products are secondary. In `mode="main"`, the product's own sections come first; each
other-product grid stays at the end with its heading, its first three cards, and one count
line whose wording the output layer adapts to the caller (`cli` or `mcp`). Pages whose
subject is a list (categories, search results, supplier catalogues) are left unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from hearth.engine.product_data import product_data
from hearth.engine.product_price import buy_box_price, visible_price
from hearth.engine.result_cards import CARD_ITEM, CARD_LIST
from hearth.engine.snapshot import Node, PageSnapshot, Rect, text_content, walk
from hearth.engine.text_price import item_price, main_heading
from hearth.engine.urls import clean_url

MAX_CARDS_SHOWN = 3
OMITTED_CARDS_META = "omitted_product_cards"
_CARD_TAGS = frozenset({"li", "div", "article", "section", "a", CARD_ITEM})
_GRID_TAGS = frozenset({"ul", "ol", "div", "section", CARD_LIST})
_WRAPPER_TAGS = frozenset({"div", "section", "article", "aside"})
_HEADING_TAGS = frozenset({"h2", "h3", "h4", "h5", "h6"})
_IGNORED = frozenset({"#comment", "script", "style", "template", "noscript", "link", "meta"})
_SKIP_ANCESTOR = frozenset({"table", "thead", "tbody", "tfoot", "tr", "td", "th", "form"})
_PRICE_RE = re.compile(
    r"(?:(?:US|CA|AU|HK|SG|NZ)?[$€£¥₹]\s*\d[\d,]*(?:\.\d{1,2})?"
    r"|(?:USD|EUR|GBP|CAD|AUD|JPY|CNY|RMB)\s*\d[\d,]*(?:\.\d{1,2})?"
    r"|\d[\d,]*(?:\.\d{1,2})?\s*(?:USD|EUR|GBP|CAD|AUD|JPY|CNY|RMB)\b)",
    re.I,
)
_STANDALONE_PRICE_RE = re.compile(
    r"^(?:(?:from|now|price|current price|sale|starting at|us)?\s*[:\-]?\s*)*"
    r"(?:(?:US|CA|AU|HK|SG|NZ)?[$€£¥₹]|USD|EUR|GBP|CAD|AUD)\s*\d[\d,]*(?:\.\d{1,2})?"
    r"(?:\s*[-\u2013\u2014~]\s*(?:(?:US|CA|AU|HK|SG|NZ)?[$€£¥₹]|USD|EUR|GBP|CAD|AUD)?\s*\d[\d,]*(?:\.\d{1,2})?)?"
    r"(?:\s*/\s*[A-Za-z]{1,15})?$",
    re.I,
)
_ALPHA_WORD = re.compile(r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\u4E00-\u9FFF]{2,}")
_SHOP_ALL_RE = re.compile(
    r"^(?:shop|view|see|browse|show|explore)\s+(?:all|more)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class ProductGridResult:
    root: Node
    moved_grids: int
    omitted_cards: int


def _collapsed(node: Node) -> str:
    return " ".join(text_content(node).split())


def _significant(children: tuple[Node, ...]) -> list[Node]:
    return [c for c in children if c.tag not in _IGNORED and (c.tag != "#text" or c.text.strip())]


def _canonical_url(href: str, base_url: str) -> tuple[str, str, str] | None:
    href = href.strip()
    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    resolved = clean_url(href, base_url)
    if not resolved or not resolved.startswith(("http://", "https://")):
        return None
    parts = urlsplit(resolved)
    return parts.netloc.lower(), parts.path.rstrip("/"), parts.query


def _card_target_url(
    node: Node, base_url: str, self_key: tuple[str, str, str] | None
) -> str | None:
    """Return the first link URL on `node` pointing to a different product than `self_key`."""
    candidates: list[str] = []
    for child in walk(node):
        if child.tag == "a":
            href = child.attrs.get("href", "").strip()
            key = _canonical_url(href, base_url)
            if key is None:
                continue
            # Same path: skip variant query links on path-addressed pages, and exact self.
            if (
                self_key is not None
                and key[:2] == self_key[:2]
                and (not self_key[2] or key[2] == self_key[2])
            ):
                continue
            candidates.append(f"{key[0]}{key[1]}?{key[2]}" if key[2] else f"{key[0]}{key[1]}")
    return candidates[0] if candidates else None


def _card_info(
    node: Node, base_url: str, self_key: tuple[str, str, str] | None
) -> tuple[bool, str] | None:
    """Return `(is_linked, identity_key)` if `node` is a compact other-product card."""
    if node.tag not in _CARD_TAGS:
        return None
    if any(c.tag in {"h1", "table", "form"} for c in walk(node)):
        return None
    text = _collapsed(node)
    if not (15 <= len(text) <= 800) or not _PRICE_RE.search(text):
        return None
    if target := _card_target_url(node, base_url, self_key):
        return True, target
    # Fallback for JS-clickable cards without `<a href>`: require an image or >=3 alphabetic
    # words besides numbers/currency, so bare price-tier rows never match.
    without_price = _PRICE_RE.sub(" ", text)
    words = _ALPHA_WORD.findall(without_price)
    has_img = any(c.tag == "img" for c in walk(node))
    if len(words) >= 3 and (has_img or len(words) >= 5):
        return False, " ".join(words[:8]).casefold()
    return None


def _direct_cards(
    container: Node, base_url: str, self_key: tuple[str, str, str] | None
) -> list[tuple[Node, bool, str]]:
    """Collect direct card children (or cards one slide-wrapper level down in a carousel)."""
    kids = _significant(container.children)
    if not kids:
        return []
    direct: list[tuple[Node, bool, str]] = []
    for child in kids:
        info = _card_info(child, base_url, self_key)
        if info is not None:
            direct.append((child, info[0], info[1]))
    if len(direct) >= 3 and len(direct) * 5 >= len(kids) * 3:
        return direct
    # Multi-page carousel: 2+ wrapper divs each holding a uniform batch of cards.
    if len(kids) >= 2 and all(c.tag in {"div", "section", "ul", "ol"} for c in kids):
        nested: list[tuple[Node, bool, str]] = []
        batches = 0
        for slide in kids:
            s_kids = _significant(slide.children)
            s_cards = [
                (sc, info[0], info[1])
                for sc in s_kids
                if (info := _card_info(sc, base_url, self_key)) is not None
            ]
            if len(s_cards) >= 2 and len(s_cards) * 5 >= len(s_kids) * 3:
                batches += 1
                nested.extend(s_cards)
            else:
                return []
        if batches >= 2 and len(nested) >= 4:
            return nested
    return []


def _valid_grid(cards: list[tuple[Node, bool, str]]) -> bool:
    if len(cards) < 3:
        return False
    linked = [key for _, is_link, key in cards if is_link]
    if len(linked) >= 3:
        return len(set(linked)) >= 3
    if len(cards) >= 4:
        return len({key for _, _, key in cards}) >= 4
    return False


def _find_grids(
    root: Node, base_url: str, self_key: tuple[str, str, str] | None
) -> list[tuple[Node, list[Node]]]:
    """Find disjoint other-product card grid containers in document order."""
    found: list[tuple[Node, list[Node]]] = []

    def visit(node: Node) -> None:
        if node.tag in _SKIP_ANCESTOR:
            return
        if node.tag in _GRID_TAGS:
            cards = _direct_cards(node, base_url, self_key)
            if _valid_grid(cards):
                found.append((node, [c for c, _, _ in cards]))
                return
        for child in node.children:
            visit(child)

    visit(root)
    return found


def _own_unlinked_price(root: Node, grid_ids: set[int]) -> bool:
    """True when an unlinked price block appears outside card grids and chrome."""

    def visit(node: Node, *, in_link: bool = False) -> bool:
        if id(node) in grid_ids or node.tag in {"nav", "header", "footer", "aside", "table"}:
            return False
        linked = in_link or node.tag == "a"
        if (
            not linked
            and node.tag in {"div", "p", "span", "strong", "b", "dd", "li"}
            and not any(c.tag == "a" for c in walk(node))
        ):
            text = _collapsed(node)
            if text and len(text) <= 60 and _STANDALONE_PRICE_RE.fullmatch(text):
                return True
        return any(visit(c, in_link=linked) for c in node.children)

    return visit(root)


def _outside_grid_chars(root: Node, grid_ids: set[int]) -> tuple[int, bool]:
    """Count non-heading text chars and detect non-grid h2-h6 headings outside candidate grids."""
    chars = 0
    has_section = False

    def visit(node: Node, *, in_heading: bool = False) -> None:
        nonlocal chars, has_section
        if id(node) in grid_ids or node.tag in {"nav", "header", "footer", "aside"}:
            return
        if node.tag in _HEADING_TAGS and _collapsed(node):
            has_section = True
            return
        heading = in_heading or node.tag == "h1"
        if node.tag == "#text" and not heading:
            chars += len(node.text.strip())
            return
        for child in node.children:
            visit(child, in_heading=heading)

    visit(root)
    return chars, has_section


def _page_h1s(root: Node) -> tuple[Node, ...]:
    found: list[Node] = []
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag in {"nav", "header", "footer", "aside", "script", "style", "template"}:
            continue
        if node.tag == "h1":
            if _collapsed(node):
                found.append(node)
            continue
        pending.extend(reversed(node.children))
    return tuple(found)


def _is_product_page(snapshot: PageSnapshot, root: Node, grid_ids: set[int]) -> bool:
    """True only when the page has its own product, never on category/search/catalogue lists."""
    if product_data(snapshot) is not None:
        return True
    h1s = _page_h1s(root) or _page_h1s(snapshot.root)
    if not h1s:
        return False
    has_own_price = (
        buy_box_price(snapshot.root) is not None
        or visible_price(snapshot.root, h1s) is not None
        or item_price(snapshot.root, main_heading(snapshot.root, h1s)) is not None
        or _own_unlinked_price(root, grid_ids)
    )
    if not has_own_price:
        return False
    outside_chars, has_section = _outside_grid_chars(root, grid_ids)
    return outside_chars >= 80 or has_section


def _omitted_note(count: int, rect: Rect | None) -> Node:
    noun = "card" if count == 1 else "cards"
    text = f'{count} more product {noun} not shown (read with mode="full" to see all).'
    return Node("p", rect=rect, children=(Node("#text", text=text, rect=rect),))


def _is_grid_header_or_chrome(node: Node) -> bool:
    """True if a sibling beside a card grid is only its heading, short filter bar, or pager."""
    if any(c.tag in {"h1", "table", "form", "pre", "blockquote"} for c in walk(node)):
        return False
    if node.tag in _HEADING_TAGS:
        return True
    text = _collapsed(node)
    if not text:
        return True
    headings = [c for c in walk(node) if c.tag in _HEADING_TAGS]
    if len(headings) == 1 and len(text) <= 140:
        return True
    # Filter tab bars, short "Sponsored products" labels, and "Shop all" links have no prose.
    if len(text) <= 260 and ". " not in text and not text.endswith("."):
        return True
    return bool(_SHOP_ALL_RE.match(text))


def _build_parents(root: Node) -> dict[int, Node]:
    parent_of: dict[int, Node] = {}
    stack = [root]
    while stack:
        cur = stack.pop()
        for child in cur.children:
            parent_of[id(child)] = cur
            stack.append(child)
    return parent_of


def _enclosing_unit(
    grid: Node, parent_of: dict[int, Node], all_grid_ids: set[int]
) -> tuple[Node, Node | None]:
    """Find the grid's enclosing section and optional immediately-preceding heading sibling."""
    cur = grid
    while (parent := parent_of.get(id(cur))) is not None:
        if parent.tag not in _WRAPPER_TAGS:
            break
        # Stop if parent wraps another distinct grid or real product content.
        if any(id(c) in all_grid_ids and c is not cur for c in walk(parent) if id(c) != id(grid)):
            break
        siblings = [c for c in _significant(parent.children) if c is not cur]
        if siblings and not all(_is_grid_header_or_chrome(s) for s in siblings):
            break
        if any(c.tag == "h1" for c in walk(parent)):
            break
        cur = parent
    # If `cur` itself has no heading inside it, check the immediately preceding sibling.
    has_heading = any(c.tag in _HEADING_TAGS for c in walk(cur))
    preceding_heading: Node | None = None
    if not has_heading and (parent := parent_of.get(id(cur))) is not None:
        sig = _significant(parent.children)
        idx = next((i for i, c in enumerate(sig) if c is cur), -1)
        if idx > 0:
            prev = sig[idx - 1]
            if prev.tag in _HEADING_TAGS or (
                prev.tag in _WRAPPER_TAGS
                and _is_grid_header_or_chrome(prev)
                and any(c.tag in _HEADING_TAGS for c in walk(prev))
            ):
                preceding_heading = prev
    return cur, preceding_heading


def _cap_grid(grid: Node, cards: list[Node]) -> tuple[Node, int]:
    """Keep the first 3 cards of `grid` and append a count line when more exist."""
    if len(cards) <= MAX_CARDS_SHOWN:
        return grid, 0
    omitted = len(cards) - MAX_CARDS_SHOWN
    kept = tuple(cards[:MAX_CARDS_SHOWN])
    list_tag = "ul" if grid.tag in {"ul", "ol", CARD_LIST} or kept[0].tag == "li" else "div"
    if list_tag == "ul":
        items = tuple(c if c.tag == "li" else Node("li", rect=c.rect, children=(c,)) for c in kept)
        capped_list = Node("ul", rect=grid.rect, children=items)
    else:
        capped_list = Node("div", rect=grid.rect, children=kept)
    return Node(
        "div", rect=grid.rect, children=(capped_list, _omitted_note(omitted, grid.rect))
    ), omitted


def _replace_node(root: Node, target_id: int, replacement: Node) -> Node:
    if id(root) == target_id:
        return replacement
    if not root.children:
        return root
    children = tuple(_replace_node(c, target_id, replacement) for c in root.children)
    if all(a is b for a, b in zip(children, root.children, strict=True)):
        return root
    return replace(root, children=children)


def _strip_nodes(root: Node, remove_ids: set[int]) -> Node | None:
    if id(root) in remove_ids:
        return None
    if not root.children:
        return root
    children = tuple(
        c for child in root.children if (c := _strip_nodes(child, remove_ids)) is not None
    )
    if len(children) == len(root.children) and all(
        a is b for a, b in zip(children, root.children, strict=True)
    ):
        return root
    return replace(root, children=children)


def reorder_and_cap_product_grids(
    root: Node, snapshot: PageSnapshot, base_url: str
) -> ProductGridResult:
    """Move other-product grids after the product's own sections and cap each to 3 cards."""
    self_key = _canonical_url(snapshot.final_url or base_url, base_url)
    grids = _find_grids(root, base_url, self_key)
    if not grids:
        return ProductGridResult(root, 0, 0)
    grid_ids = {id(g) for g, _ in grids}
    if not _is_product_page(snapshot, root, grid_ids):
        return ProductGridResult(root, 0, 0)

    parent_of = _build_parents(root)
    units: list[tuple[Node, Node | None, Node, list[Node]]] = []
    claimed: set[int] = set()
    for grid, cards in grids:
        unit, heading = _enclosing_unit(grid, parent_of, grid_ids)
        if id(unit) in claimed:
            continue
        claimed.add(id(unit))
        if heading is not None:
            claimed.add(id(heading))
        units.append((unit, heading, grid, cards))

    moved_sections: list[Node] = []
    omitted_total = 0
    for unit, heading, grid, cards in units:
        capped, omitted = _cap_grid(grid, cards)
        omitted_total += omitted
        section = _replace_node(unit, id(grid), capped)
        if heading is not None:
            section = Node(
                "section", rect=heading.rect or section.rect, children=(heading, section)
            )
        moved_sections.append(section)

    stripped = _strip_nodes(root, claimed) or root
    reordered = replace(stripped, children=(*stripped.children, *moved_sections))
    return ProductGridResult(reordered, len(moved_sections), omitted_total)
