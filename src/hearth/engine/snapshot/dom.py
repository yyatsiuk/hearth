"""Pure operations on the nodes of a page snapshot."""

from __future__ import annotations

from dataclasses import replace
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
    if len(children) == len(node.children) and all(
        child is original for child, original in zip(children, node.children, strict=True)
    ):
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


def flatten_dom(root: Node) -> Node:
    """Bound recursive consumers while keeping text beyond the supported DOM depth."""
    built: dict[int, Node] = {}
    pending = [(root, 0, False)]
    while pending:
        node, depth, visited = pending.pop()
        if depth >= 127 and node.children:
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
