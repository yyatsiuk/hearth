"""Pure operations on the nodes of a page snapshot."""

from __future__ import annotations

from dataclasses import replace
from operator import is_
from typing import TYPE_CHECKING

from hearth.engine.snapshot.collapsed_tables import collapsed_table

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node


def text_content(node: Node) -> str:
    if not node.children:
        return node.text
    parts: list[str] = []
    stack = [node]
    while stack:
        item = stack.pop()
        if item.text:
            parts.append(item.text)
        if item.children:
            stack.extend(reversed(item.children))
    return "".join(parts)


def with_children(node: Node, children: tuple[Node, ...]) -> Node:
    """`node` itself when `children` are the very same nodes, else a copy that holds them."""
    # Every rewriting pass asks this of every node and almost always gets `node` back, so the
    # comparison runs without a Python frame per child.
    current = node.children
    if children is current or (len(children) == len(current) and all(map(is_, children, current))):
        return node
    return replace(node, children=children)


def _flat_text(root: Node) -> tuple[Node, ...]:
    """Retain deep prose in document order without bringing hidden/script text into view."""
    result: list[Node] = []
    pending = [(root, False)]
    while pending:
        node, reveal = pending.pop()
        reveal = reveal or node.tag == "details" or node.attrs.get("role") == "tabpanel"
        if node.tag in {"script", "style", "template", "noscript", "head"}:
            continue
        hidden = (
            node.styles.get("display") == "none"
            or node.styles.get("visibility") in {"hidden", "collapse"}
            or (node.styles.get("opacity") == "0" and not node.was_visible)
        )
        if hidden and not reveal:
            continue
        if node.text:
            result.append(replace(node, tag="#text", children=()))
        pending.extend((child, reveal) for child in reversed(node.children))
    return tuple(result)


# A node this deep keeps its text but not its structure.
_MAX_DEPTH = 127


def _too_deep(root: Node) -> bool:
    """Whether any node at the depth limit still has children, read one level at a time."""
    level: list[Node] = [root]
    for _ in range(_MAX_DEPTH):
        level = [child for node in level for child in node.children]
        if not level:
            return False
    return any(node.children for node in level)


def flatten_dom(root: Node) -> Node:
    """Bound recursive consumers while keeping text beyond the supported DOM depth."""
    if not _too_deep(root):
        return root  # nothing to flatten: the walk below would return this same node
    built: dict[int, Node] = {}
    pending = [(root, 0, False)]
    while pending:
        node, depth, visited = pending.pop()
        if depth >= _MAX_DEPTH and node.children:
            built[id(node)] = replace(
                node, children=tuple(text for child in node.children for text in _flat_text(child))
            )
        elif visited:
            built[id(node)] = with_children(node, tuple(built[id(c)] for c in node.children))
        else:
            pending.append((node, depth, True))
            pending.extend((child, depth + 1, False) for child in reversed(node.children))
    return built[id(root)]


def revealable(node: Node) -> bool:
    # Hidden panels are still reading material; never click to reveal them. A table whose
    # rows wait behind a visible "show" control is one too (collapsed_tables.py).
    return (
        node.tag == "details"
        or node.attrs.get("role") == "tabpanel"
        or "accordion" in node.attrs.get("class", "").lower()
        or collapsed_table(node) is not None
    )
