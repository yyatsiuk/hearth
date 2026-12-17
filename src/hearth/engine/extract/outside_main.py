"""Running text that a page keeps outside its main region, beside a grid.

A shop category or a listing marks the grid of cards as `<main>` and puts its own description in
a block after it (an introduction to the range, buying advice). Reading `<main>` alone returned
the grid without the only prose on the page. The prose is added back only when the main region
is itself mostly cards (little running text), so an article never gains its comments or author
box, and a header or a menu is never taken for it.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from hearth.engine.extract.story_lists import prose_chars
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
