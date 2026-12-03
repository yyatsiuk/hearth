"""Static tables and labelled sections present behind a product page's disclosure controls."""

from collections.abc import Mapping

from hearth.engine.content import HIDDEN_STYLE
from hearth.engine.extract.selection.controls import hidden
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

_HEADINGS = {"h2", "h3", "h4", "h5", "h6"}


def _elements(node: Node) -> list[Node]:
    return [
        c for c in node.children if c.tag != "#comment" and (c.tag != "#text" or c.text.strip())
    ]


def _independently_hidden(node: Node) -> bool:
    return hidden(node) or bool(HIDDEN_STYLE.search(node.attrs.get("style", "")))


def _cell_content(node: Node) -> Node:
    return with_children(
        node,
        tuple(_cell_content(child) for child in node.children if not _independently_hidden(child)),
    )


def collapsed_product_table(node: Node) -> tuple[Node, Node] | None:
    """A visible section heading followed only by a collapsed, populated data table."""
    parts = _elements(node) if node.tag in {"section", "div"} and len(node.children) >= 2 else []
    if len(parts) != 2 or parts[0].tag not in _HEADINGS or not parts[0].rect:
        return None
    slot = parts[1]
    if slot.rect is not None or slot.tag not in {"div", "table"}:
        return None
    table = slot
    while table.tag == "div" and len(children := _elements(table)) == 1:
        table = children[0]
        if _independently_hidden(table):
            break
    if table.tag != "table" or (table is not slot and _independently_hidden(table)):
        return None
    # Require ordinary rows and static cell text. Forms, links and embedded content
    # are not table values to import from an unbound hidden container.
    allowed = {"table", "tbody", "thead", "tfoot", "tr", "td", "th", "span", "b", "strong", "#text"}
    table = _cell_content(table)
    if any(n.tag not in allowed for n in walk(table)):
        return None
    rows = [_elements(n) for n in walk(table) if n.tag == "tr"]
    if (
        len(rows) < 2
        or len(rows[0]) < 2
        or any(
            len(row) != len(rows[0])
            or not all(c.tag in {"td", "th"} and text_content(c).strip() for c in row)
            for row in rows
        )
    ):
        return None
    return slot, table


def _has_value(node: Node) -> bool:
    if node.tag in _HEADINGS | {"a", "button", "input", "select", "nav"} or hidden(node):
        return False
    return bool(node.rect and node.text.strip()) or any(_has_value(c) for c in node.children)


def visible_tab_section(tab: Node, target: str, parents: Mapping[int, Node]) -> bool:
    """Some tab lists scroll to visible named sections without mounting their ARIA panels."""
    if tab.attrs.get("role") != "tab":
        return False
    group = parents.get(id(tab))
    if group is None or group.attrs.get("role") != "tablist":
        return False
    while (parent := parents.get(id(group))) is not None:
        siblings = _elements(parent)
        index = next(i for i, n in enumerate(siblings) if n is group)
        for section in siblings[index + 1 :]:
            if section.rect is None or section.tag not in {"article", "section", "div"}:
                continue
            # Match an identifier printed on the section itself, not arbitrary page text.
            if not any(
                value and target.endswith("-" + value)
                for name, value in section.attrs.items()
                if name in {"id", "data-section", "data-module-name"}
            ):
                continue
            heading = next((n for n in walk(section) if n.tag in _HEADINGS and n.rect), None)
            if heading:
                return _has_value(section)
        if len(siblings) != 1:
            break
        group = parent
    return False
