"""Read the displayed cells of native and ARIA tables without crossing table boundaries."""

import re
from collections.abc import Iterator
from dataclasses import replace
from itertools import pairwise

from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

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


def cell_button(node: Node) -> Node:
    """Keep a button's displayed field value, including its inline formatting."""
    if re.match(r"add to (?:cart|basket|bag)\b", node.attrs.get("aria-label", ""), re.I) and (
        re.fullmatch(r"add(?: to (?:cart|basket|bag))?", text_content(node).strip(), re.I)
    ):
        return node

    def displayed(child: Node) -> Node | None:
        box = child.rect
        # A small positioned wrapper can still contain visible values. Only omit a toggle prompt.
        if (
            box
            and box.width <= 2
            and box.height <= 2
            and child.styles.get("position") == "absolute"
            and re.fullmatch(
                r"(?:collapse|expand) (?:group |section )?heading",
                text_content(child).strip(),
                re.I,
            )
        ):
            return None
        return with_children(child, tuple(v for c in child.children if (v := displayed(c))))

    return replace(
        node, tag="span", children=tuple(v for c in node.children if (v := displayed(c)))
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


_DIV_TABLE_COMPLEX = frozenset(
    {
        "table",
        "pre",
        "code",
        "ul",
        "ol",
        "dl",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "img",
    }
)
_CELL_BLOCK = frozenset({"div", "p", "section", "span", "td", "th", "li", "dt", "dd"})


def _div_table_cells(row: Node, *, css_table: bool) -> tuple[Node, ...] | None:
    cells = tuple(
        c for c in row.children if c.tag != "#comment" and (c.tag != "#text" or c.text.strip())
    )
    if not cells or any(c.tag not in _CELL_BLOCK for c in cells):
        return None
    if css_table and not all(c.styles.get("display") == "table-cell" for c in cells):
        return None
    for cell in cells:
        if any(n.tag in _DIV_TABLE_COMPLEX for n in walk(cell)):
            return None
        if len(" ".join(text_content(cell).split())) > 100:
            return None
    return cells


def _css_table_rows(node: Node) -> tuple[Node, ...] | None:
    if node.styles.get("display") not in {"table", "inline-table"}:
        return None
    rows: list[Node] = []
    for child in node.children:
        if child.tag == "#comment" or (child.tag == "#text" and not child.text.strip()):
            continue
        disp = child.styles.get("display", "")
        if disp == "table-row":
            rows.append(child)
        elif disp in {"table-header-group", "table-row-group", "table-footer-group"}:
            group_rows = [
                r
                for r in child.children
                if r.tag != "#comment" and (r.tag != "#text" or r.text.strip())
            ]
            if not group_rows or not all(
                r.styles.get("display") == "table-row" for r in group_rows
            ):
                return None
            rows.extend(group_rows)
        else:
            return None
    return tuple(rows) if len(rows) >= 2 else None


def _aligned_columns(grid: list[tuple[Node, ...]]) -> bool:
    """Accept anonymous cells only when layout shows distinct rows in stable columns."""
    previous_bottom: float | None = None
    first_columns: list[float] = []
    for row in grid:
        boxes = [
            cell.rect for cell in row if cell.rect and cell.rect.width > 0 and cell.rect.height > 0
        ]
        if len(boxes) != len(row):
            return False
        # Cells share a horizontal strip. Successive rows occupy different strips.
        top = max(box.y for box in boxes)
        bottom = min(box.y + box.height for box in boxes)
        if bottom <= top or (previous_bottom is not None and top < previous_bottom - 4):
            return False
        if any(a.x + a.width > b.x + 4 for a, b in pairwise(boxes)):
            return False
        columns = [b.x for b in boxes]
        if first_columns and any(
            abs(x - y) > 32 for x, y in zip(first_columns, columns, strict=True)
        ):
            return False
        if not first_columns:
            first_columns = columns
        previous_bottom = bottom
    return True


def _link_only(cell: Node) -> bool:
    text = " ".join(text_content(cell).split())
    if not text:
        return False
    linked = sum(len(" ".join(text_content(a).split())) for a in walk(cell) if a.tag == "a")
    return linked >= len(text)


def _as_table(node: Node, rows: tuple[Node, ...], grid: list[tuple[Node, ...]]) -> Node:
    return replace(
        node,
        tag="table",
        children=tuple(
            replace(row, tag="tr", children=tuple(replace(c, tag="td") for c in cells))
            for row, cells in zip(rows, grid, strict=True)
        ),
    )


def _flex_div_table(node: Node) -> tuple[tuple[Node, ...], list[tuple[Node, ...]]] | None:
    rows = tuple(
        c for c in node.children if c.tag != "#comment" and (c.tag != "#text" or c.text.strip())
    )
    if len(rows) < 2 or len({r.tag for r in rows}) != 1 or rows[0].tag not in {"div", "li"}:
        return None
    grid = [cells for row in rows if (cells := _div_table_cells(row, css_table=False))]
    if len(grid) != len(rows) or len({len(r) for r in grid}) != 1:
        return None
    if not (3 <= len(grid[0]) <= 12) or not _used_text(node, rows) or not _aligned_columns(grid):
        return None
    all_cells = [c for row in grid for c in row]
    if sum(_link_only(c) for c in all_cells) * 2 >= len(all_cells):
        return None
    data_cells = [c for row in grid for c in row[1:]]
    measured = sum(any(char.isdecimal() for char in text_content(c)) for c in data_cells)
    if not data_cells or measured * 4 < len(data_cells):
        return None
    return rows, grid


def normalize_div_table(node: Node) -> Node:
    """Promote a `div`-built table (CSS table or uniform >=3-column data grid) to `<table>`."""
    if node.tag not in {"div", "section", "ul"} or is_table(node):
        return node
    if (css_rows := _css_table_rows(node)) is not None:
        grid = [cells for row in css_rows if (cells := _div_table_cells(row, css_table=True))]
        if (
            len(grid) == len(css_rows)
            and len({len(r) for r in grid}) == 1
            and 2 <= len(grid[0]) <= 12
            and _used_text(node, css_rows)
        ):
            return _as_table(node, css_rows, grid)
    if (flex := _flex_div_table(node)) is not None:
        return _as_table(node, *flex)
    return node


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
