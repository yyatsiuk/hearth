"""Running text that a page keeps outside its main region, beside a grid.

A shop category or a listing marks the grid of cards as `<main>` and puts its own description in
a block after it (an introduction to the range, buying advice). Reading `<main>` alone returned
the grid without the only prose on the page. The prose is added back only when the main region
is itself mostly cards (little running text), so an article never gains its comments or author
box, and a header or a menu is never taken for it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

from hearth.engine.extract.story_lists import prose_chars
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, subtree_stats, walk

# A block with this many characters of running text is a description, not a caption or a label.
PROSE_MIN = 400
# Under this share of its text as running text, the main region is a grid of cards.
GRID_SHARE = 0.3
# Page furniture that survives pruning with prose in it (a lead-in, a footer note).
_FURNITURE = frozenset({"header", "nav", "aside", "footer"})
_INERT = frozenset({"#text", "script", "style"})
# A block with form controls is a sign-in or signup panel, whatever it says around them.
_CONTROLS = frozenset({"form", "input", "select", "textarea"})
# The name of a documented thing, such as Basin.Alder, basin::Alder or basin/Alder~Birch.
_QUALIFIED = re.compile(r"[^\W\d]\w*(?:(?:::|[./~#])[^\W\d]\w*)+")
_NOT_WORD = re.compile(r"[\W_]+")
_PAGE_FILE = re.compile(r"\.(?:x?html?|php|aspx?|jsp)$", re.IGNORECASE)
_TITLES = frozenset({"h1", "h2"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# A block of these with this share of its text in links is a menu or an advertisement.
_CODE = frozenset({"pre", "code"})
_GROUPS = frozenset({"div", "section", "ul", "ol"})
_LINKED = 0.6


@dataclass(frozen=True, slots=True)
class _Found:
    """The blocks of prose outside the main region, before it and after it in page order."""

    before: tuple[Node, ...]
    after: tuple[Node, ...]


def _holders(node: Node, main: Node, found: set[int]) -> bool:
    """Whether `main` is at or under `node`; the ids of the nodes above it go into `found`."""
    holds = node is main
    for child in node.children:
        holds = _holders(child, main, found) or holds
    if holds and node is not main:
        found.add(id(node))
    return holds


def _blocks(node: Node, main: Node, holders: set[int]) -> Iterator[Node | None]:
    """The outermost prose blocks around `main` in page order; None marks where `main` is."""
    if node is main:
        yield None
    elif node.tag in _INERT or node.tag in _FURNITURE:
        return
    elif id(node) not in holders and prose_chars(node) >= PROSE_MIN:
        if not any(item.tag in _CONTROLS for item in walk(node)):
            yield node
    else:
        for child in node.children:
            yield from _blocks(child, main, holders)


def _found(root: Node, main: Node) -> _Found:
    holders: set[int] = set()
    _holders(root, main, holders)
    before: list[Node] = []
    after: list[Node] = []
    seen = False
    for block in _blocks(root, main, holders):
        if block is None:
            seen = True
        else:
            (after if seen else before).append(block)
    return _Found(tuple(before), tuple(after))


def with_outside_prose(root: Node, main: Node, selected: Node) -> Node:
    """`selected` between the prose blocks of the page that lie outside `main`, if `main` is a grid.

    `selected` is `main` or `main` under its heading; the blocks keep their page order.
    """
    if prose_chars(main) >= GRID_SHARE * subtree_stats(main).stripped:
        return selected
    found = _found(root, main)
    if not (found.before or found.after):
        return selected
    return Node("div", children=(*found.before, selected, *found.after), rect=selected.rect)


def _words(text: str) -> list[str]:
    return [word for word in _NOT_WORD.split(text.casefold()) if word]


def _address(url: str) -> str:
    """The letters and digits of the last part of the page's address."""
    last = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    return "".join(_words(_PAGE_FILE.sub("", last)))


def _names(node: Node, address: str) -> bool:
    """Whether the text of `node` is the qualified name of what the page documents.

    Such a name, making up half of the page's address, tells the head of a reference page from the
    furniture above a story: a logo, a section or a product (Basin.js) can stand in the title too.
    """
    text = text_content(node).strip()
    found = _QUALIFIED.match(text)
    if not found or (found.end() < len(text) and "::" not in found[0]):
        return False
    stats = subtree_stats(node)
    words = _words(found[0])
    return (
        stats.anchor_chars < stats.stripped
        and all(word in address for word in words)
        and sum(map(len, words)) * 2 >= len(address)
    )


def _named(node: Node, address: str) -> Node | None:
    """The first element that names the page, outside links."""
    if node.tag in {"#text", "a"}:
        return None
    if _names(node, address):
        return node
    return next((n for child in node.children if (n := _named(child, address))), None)


def _linked(node: Node) -> bool:
    stats = subtree_stats(node)
    return node.tag in _GROUPS and 0 < stats.stripped * _LINKED <= stats.anchor_chars


def _without_links(node: Node) -> Node:
    """`node` without the groups in it that are mostly links."""
    if not subtree_stats(node).anchors:
        return node
    return with_children(node, tuple(_without_links(c) for c in node.children if not _linked(c)))


def _described(blocks: Iterable[Node]) -> Iterator[Node]:
    """The blocks after the name that describe it, up to the next heading.

    A promotion links somewhere or asks for something; a description that links shows code.
    """
    for block in blocks:
        tags = {node.tag for node in walk(block)}
        if tags & _HEADINGS:
            return
        if not tags & _CONTROLS and ("a" not in tags or tags & _CODE):
            yield block


def _from_name(node: Node, named: Node) -> Node:
    """`node` from the name of the page on; before it only what holds no link (a table of facts)."""
    if node is named:
        return node
    at = next(i for i, c in enumerate(node.children) if any(item is named for item in walk(c)))
    before = (child for child in node.children[:at] if not subtree_stats(child).anchors)
    after = _described(node.children[at + 1 :])
    return with_children(node, (*before, _from_name(node.children[at], named), *after))


def _beside(node: Node, main: Node, holders: set[int]) -> list[Node]:
    """The blocks before `main` in page order, beside it or beside a block that holds it."""
    found: list[Node] = []
    for child in node.children:
        if child is main:
            break
        if id(child) in holders:
            return [*found, *_beside(child, main, holders)]
        found.append(child)
    return found


def with_page_head(root: Node, main: Node, url: str) -> Node:
    """`main` of a reference page behind the head that names what it documents.

    The name, the import line and the description can stand in a block before the members. A main
    block with one `<h1>` has its own title.
    """
    address = _address(url)
    titles = [n for n in walk(main) if n.tag in _TITLES]
    if sum(n.tag == "h1" for n in titles) == 1 or any(_names(n, address) for n in titles):
        return main
    holders: set[int] = set()
    _holders(root, main, holders)
    blocks = _beside(root, main, holders)
    for at in range(len(blocks) - 1, -1, -1):
        if named := _named(blocks[at], address):
            head = _without_links(_from_name(blocks[at], named))
            after = _described(blocks[at + 1 :])
            return Node("div", children=(head, *after, main), rect=main.rect)
    return main
