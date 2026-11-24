"""Read the displayed cells of native and ARIA tables without crossing table boundaries."""

import re
from collections.abc import Iterator
from dataclasses import replace

from hearth.engine.snapshot import Node, text_content, walk

_GRID = frozenset({"table", "grid", "treegrid"})
_CELL_ROLES = {"columnheader": "th", "rowheader": "th", "gridcell": "td", "cell": "td"}
_INLINE_NONE = re.compile(r"(?:^|;)\s*display\s*:\s*none\s*(?:!important\s*)?(?:;|$)", re.I)


def is_table(node: Node) -> bool:
    return node.tag == "table" or node.attrs.get("role") in _GRID


def is_row(node: Node) -> bool:
    return node.tag == "tr" or node.attrs.get("role") == "row"


def own_hidden(node: Node) -> bool:
    # CDP has no computed styles for some filtered-out rows (SWE-bench). A closed
    # ancestor by itself is different: its rows have no independent display:none.
    return node.rect is None and (
        "hidden" in node.attrs
        or node.styles.get("display") == "none"
        or bool(_INLINE_NONE.search(node.attrs.get("style", "")))
    )


def filtered_checkbox_row(node: Node) -> bool:
    # Hidden schedules can carry real rows in a readable tab. A checkbox surviving
    # without any of its row's rendered cells is only a selection control (SWE-bench).
    return (
        is_row(node)
        and own_hidden(node)
        and any(
            child.tag == "input" and child.attrs.get("type") == "checkbox" for child in walk(node)
        )
    )


def is_cell(node: Node) -> bool:
    return node.tag in {"td", "th"} or node.attrs.get("role") in _CELL_ROLES


def tooltip_label(node: Node) -> bool:
    # A price or its unit can be a glossary trigger (the Anthropic price table).
    # Keep the literal label of a displayed help button, without its popup or action.
    return (
        node.tag == "button"
        and node.rect is not None
        and "cursor-help" in node.attrs.get("class", "").split()
        and len(node.children) == 1
        and node.children[0].tag == "#text"
        and bool(node.children[0].text.strip())
    )


def _parts(root: Node, *, rows: bool) -> Iterator[Node]:
    pending = list(reversed(root.children))
    while pending:
        node = pending.pop()
        if is_table(node) or own_hidden(node):
            continue
        if is_row(node) if rows else is_cell(node):
            yield node
        else:
            pending.extend(reversed(node.children))


def table_rows(table: Node) -> Iterator[Node]:
    return _parts(table, rows=True)


def row_cells(row: Node) -> Iterator[Node]:
    return _parts(row, rows=False)


def header_row(row: Node) -> bool:
    cells = tuple(row_cells(row))
    return bool(cells) and all(
        cell.attrs.get("role") == "columnheader"
        or (cell.tag == "th" and cell.attrs.get("scope") != "row")
        for cell in cells
    )


def indexed_window_row(row: Node) -> bool:
    return (
        "data-index" in row.attrs
        and row.styles.get("position") == "absolute"
        and "translate" in row.attrs.get("style", "")
    )


def _used_text(root: Node, parts: tuple[Node, ...]) -> bool:
    # A grid may include captions, toolbars or disclosure text. Keep the original
    # rendering when conversion would discard text outside the recognized cells or rows.
    included = {id(node) for node in parts}
    pending = [root]
    while pending:
        node = pending.pop()
        if id(node) in included:
            continue
        if node.tag != "#comment" and node.text.strip():
            return False
        pending.extend(node.children)
    return True


def normalize_grid(grid: Node) -> Node:
    if grid.tag == "table" or grid.attrs.get("role") not in _GRID:
        return grid
    rows = tuple(table_rows(grid))
    if not rows or not header_row(rows[0]) or not _used_text(grid, rows):
        return grid
    converted = []
    for row in rows:
        cells = tuple(row_cells(row))
        if not cells or not _used_text(row, cells):
            return grid
        converted.append(
            replace(row, tag="tr", children=tuple(_native_cell(cell) for cell in cells))
        )
    return replace(grid, tag="table", children=tuple(converted))


def _native_cell(cell: Node) -> Node:
    attrs = dict(cell.attrs)
    for name in ("colspan", "rowspan"):
        if f"aria-{name}" in attrs:
            attrs.setdefault(name, attrs[f"aria-{name}"])
    tag = _CELL_ROLES.get(attrs.get("role", ""), cell.tag)
    if cell.tag == "a":
        attrs.pop("href", None)
        return replace(cell, tag=tag, attrs=attrs, children=(cell,))
    return replace(cell, tag=tag, attrs=attrs)


def empty_table(table: Node) -> bool:
    rows = tuple(table_rows(table))
    if not rows or not header_row(rows[0]):
        return False
    data = tuple(row for row in rows[1:] if not header_row(row) and tuple(row_cells(row)))
    expected = table.attrs.get("aria-rowcount", "")
    declared = expected.isascii() and expected.isdecimal() and len(expected) <= 8
    has_slot = data or (declared and int(expected) > len(rows))
    # An image or checkbox can be the content of a data table in its own right.
    return bool(has_slot) and not any(
        child.text.strip() or child.tag in {"a", "img", "input"}
        for row in data
        for child in walk(row)
    )


def citation_summary(root: Node) -> Node | None:
    """A compact, numeric citation summary can live in a navigation rail."""
    for table in walk(root):
        if table.tag != "table" or not table.rect:
            continue
        rows = tuple(table_rows(table))
        if not 3 <= len(rows) <= 5 or not header_row(rows[0]):
            continue
        metrics = set()
        for row in rows[1:]:
            values = tuple(" ".join(text_content(cell).split()) for cell in row_cells(row))
            if len(values) >= 2 and all(re.fullmatch(r"[\d, .]+", value) for value in values[1:]):
                metrics.add(values[0].casefold())
        if {"citations", "h-index", "i10-index"} <= metrics:
            return table
    return None
