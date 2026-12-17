"""A table whose rows hide behind a visible "show" control: the rows are reading material.

A reference site's script puts a toggle (`role="button"`, `aria-expanded="false"`, labelled
"show") in the first header cell and sets `display:none` on every other row. The same page read
without scripts has all its rows, so a rendered read that drops them reads less than plain HTTP.
Pure operations on snapshot nodes; what surrounds the table (navigation, dialogs) is the
caller's to exclude, because a node does not know its ancestors.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node

_CONTROL_TAGS = {"a", "button"}


def _text(node: Node) -> str:
    """The words under `node`, whitespace folded. (dom.py imports this module, so not its copy.)"""
    parts: list[str] = []
    pending = [node]
    while pending:
        item = pending.pop()
        parts.append(item.text)
        pending.extend(reversed(item.children))
    return " ".join("".join(parts).split())


def _hidden(node: Node, laid_out: bool) -> bool:
    """Whether the node is hidden: by style, or (in a captured page) because it has no box.

    Chrome records no computed style and no box for a node under `display:none`, so a page
    that was laid out shows its hidden rows as nodes without a rectangle. A page read without
    layout has no rectangles at all and says it only through style or attributes.
    """
    return (
        node.styles.get("display") == "none"
        or node.styles.get("visibility") in {"hidden", "collapse"}
        or "hidden" in node.attrs
        or node.attrs.get("aria-hidden") == "true"
        or (laid_out and node.rect is None)
        or "display:none" in node.attrs.get("style", "").replace(" ", "")
    )


def _rows(table: Node, laid_out: bool) -> Iterator[tuple[Node, bool]]:
    """The table's own rows (not a nested table's) and whether each is hidden, itself or by a
    hidden row group."""
    pending = [(child, False) for child in reversed(table.children)]
    while pending:
        node, outer = pending.pop()
        if node.tag == "table":
            continue
        hidden = outer or _hidden(node, laid_out)
        if node.tag == "tr":
            yield node, hidden
        else:
            pending.extend((child, hidden) for child in reversed(node.children))


def _ids(table: Node) -> set[str]:
    pending = [table]
    found: set[str] = set()
    while pending:
        node = pending.pop()
        if ident := node.attrs.get("id"):
            found.add(ident)
        pending.extend(node.children)
    return found


def _descendants(zone: Node) -> Iterator[Node]:
    pending = [zone]
    while pending:
        node = pending.pop()
        if node.tag == "table" and node is not zone:
            continue
        yield node
        pending.extend(reversed(node.children))


def _closed_control(node: Node, inside: set[str], laid_out: bool) -> bool:
    attrs = node.attrs
    return (
        attrs.get("aria-expanded") == "false"
        and (node.tag in _CONTROL_TAGS or attrs.get("role") == "button")
        and attrs.get("aria-haspopup", "false") == "false"
        and not _hidden(node, laid_out)
        # A control that names another element opens that element, not these rows.
        and all(ident in inside for ident in attrs.get("aria-controls", "").split())
    )


@dataclass(frozen=True, slots=True)
class CollapsedTable:
    control: Node
    zone: Node  # the caption or first visible row that holds the control


def collapsed_table(node: Node) -> CollapsedTable | None:
    """The control that holds back this table's other rows, or None.

    Every row but the one beside the control must be hidden, and some hidden row must hold text:
    a table with visible data rows, or no hidden ones, has nothing behind a control.
    """
    if node.tag != "table":
        return None
    laid_out = node.rect is not None
    rows = list(_rows(node, laid_out))
    shown = [row for row, hidden in rows if not hidden]
    if len(shown) > 1 or not any(hidden and _text(row) for row, hidden in rows):
        return None
    captions = [c for c in node.children if c.tag == "caption" and not _hidden(c, laid_out)]
    inside = _ids(node)
    for zone in (*captions, *shown):
        for item in _descendants(zone):
            if _closed_control(item, inside, laid_out):
                return CollapsedTable(item, zone)
    return None


def _without(node: Node, target: Node) -> Node:
    if any(child is target for child in node.children):
        return replace(node, children=tuple(c for c in node.children if c is not target))
    children = tuple(_without(child, target) for child in node.children)
    return (
        node
        if all(a is b for a, b in zip(children, node.children, strict=True))
        else replace(node, children=children)
    )


def opened_table(node: Node) -> Node | None:
    """The table without its toggle, or None when its rows are not behind a control.

    The toggle's label ("show") is the page's chrome; left in, it is glued to the caption.
    A control that is itself the caption keeps its words.
    """
    if (found := collapsed_table(node)) is None:
        return None
    label, title = _text(found.control), _text(found.zone)
    if not label or label == title:
        return node
    return _without(node, found.control)
