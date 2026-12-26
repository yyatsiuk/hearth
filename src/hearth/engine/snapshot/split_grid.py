"""Join the rows of a grid that keeps its frozen columns in a part of their own.

Such a grid draws one list of rows for the frozen columns and another for the rest, side by
side. Read in document order that is a list of names and then a list of loose values, and nobody
can tell which value is whose. The grid says itself which halves belong together: each carries
the row's `aria-rowindex`, and each cell its `aria-colindex`. The page is changed after its
capture, so Python reads it (docs/DESIGN.md section 5), as it does one with restored rows.
"""

from dataclasses import replace

from hearth.engine.extract.drawn_tables import row_cells, table_rows, used_text
from hearth.engine.snapshot.dom import with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk

_GRIDS = frozenset({"grid", "treegrid", "table"})


def join_split_rows(snapshot: PageSnapshot) -> PageSnapshot:
    joined: dict[int, Node] = {}
    for node in walk(snapshot.root):
        if node.attrs.get("role") in _GRIDS and (whole := _whole(node)) is not None:
            joined[id(node)] = whole
    if not joined:
        return snapshot
    return replace(snapshot, root=_with(snapshot.root, joined))


def _whole(grid: Node) -> Node | None:
    """The grid with one row for each index, or None when it is not split or not certain."""
    parts = tuple(table_rows(grid))
    rows: dict[int, dict[int, Node]] = {}
    first: dict[int, Node] = {}
    pieces = 0
    for part in parts:
        cells = tuple(row_cells(part))
        if not cells:
            continue
        index = _number(part, "aria-rowindex")
        columns = [_number(cell, "aria-colindex") for cell in cells]
        if index is None or None in columns or not used_text(part, cells):
            return None
        row = rows.setdefault(index, {})
        first.setdefault(index, part)
        for column, cell in zip(columns, cells, strict=True):
            if column is None or column in row:
                return None  # Two cells for one place: the numbers are not this row's.
            row[column] = cell
        pieces += 1
    if pieces == len(rows) or not used_text(grid, parts):
        return None
    if len({frozenset(row) for row in rows.values()}) != 1:
        return None  # A half that was not drawn would shift the values under other headings.
    return replace(
        grid,
        children=tuple(
            replace(
                first[index],
                children=tuple(
                    _without_box(cell) if cell.attrs.get("role") == "columnheader" else cell
                    for _, cell in sorted(row.items())
                ),
            )
            for index, row in sorted(rows.items())
        ),
    )


def _without_box(cell: Node) -> Node:
    """A heading without the box that would select its whole column: a control, not its text."""
    if cell.tag == "input" and cell.attrs.get("type") == "checkbox":
        return replace(cell, tag="#comment", children=())
    return with_children(cell, tuple(_without_box(child) for child in cell.children))


def _number(node: Node, name: str) -> int | None:
    value = node.attrs.get(name, "")
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 8 else None


def _with(node: Node, joined: dict[int, Node]) -> Node:
    if id(node) in joined:
        return joined[id(node)]
    return with_children(node, tuple(_with(child, joined) for child in node.children))
