"""Bind additional rows to the exact table and ordering observed in Chrome."""

from dataclasses import replace
from typing import Literal

from pydantic import BaseModel, Field

from hearth.engine.extract.drawn_tables import header_row, is_table, row_cells, table_rows
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

ROW_LIMIT = 1200
COLUMN_LIMIT = 40


class CellReading(BaseModel):
    text: str = Field(max_length=1000)
    href: str | None = Field(default=None, max_length=2000)


class RowReading(BaseModel):
    index: int = Field(ge=1, le=10_000_000)
    cells: tuple[CellReading, ...] = Field(min_length=2, max_length=COLUMN_LIMIT)


class TableReading(BaseModel):
    id: str = Field(max_length=200)
    kind: Literal["loaded", "aria", "data-index"]
    total: int | None = Field(gt=0, le=10_000_000)
    anchors: tuple[RowReading, ...] = Field(min_length=1, max_length=ROW_LIMIT)
    rows: tuple[RowReading, ...] = Field(min_length=1, max_length=ROW_LIMIT)


def _visible_rows(table: Node) -> tuple[Node, ...]:
    return tuple(
        row
        for row in table_rows(table)
        if row.rect and not header_row(row) and text_content(row).strip()
    )


def _values(row: Node) -> tuple[str, ...]:
    return tuple(" ".join(text_content(cell).split()) for cell in row_cells(row))


def _matches_index(row: Node, index: int, kind: str) -> bool:
    if kind == "data-index":
        return row.attrs.get("data-index") == str(index - 1)
    return kind == "loaded" or row.attrs.get("aria-rowindex") == str(index)


def _matches(table: Node, reading: TableReading) -> bool:
    if table.attrs.get("id", "") != reading.id:
        return False
    rows = _visible_rows(table)
    if len(rows) != len(reading.anchors):
        return False
    return all(
        _values(row) == tuple(cell.text for cell in anchor.cells)
        and _matches_index(row, anchor.index, reading.kind)
        for row, anchor in zip(rows, reading.anchors, strict=True)
    )


def _new_row(table: Node, row: RowReading, model: Node, kind: str) -> Node:
    native = table.tag == "table"
    assert model.rect is not None
    box = model.rect
    cells = []
    for cell in row.cells:
        content = Node("#text", text=cell.text, rect=box)
        if cell.href and cell.text:
            content = Node("a", attrs={"href": cell.href}, rect=box, children=(content,))
        cells.append(
            Node(
                "td" if native else "div",
                attrs={} if native else {"role": "gridcell"},
                rect=box,
                children=(content,),
            )
        )
    index = (
        {"data-index": str(row.index - 1)}
        if kind == "data-index"
        else {"aria-rowindex": str(row.index)}
    )
    return Node(
        "tr" if native else "div",
        attrs={**index, **({} if native else {"role": "row"})},
        rect=box,
        children=tuple(cells),
    )


def _insert(table: Node, originals: tuple[Node, ...], rows: tuple[Node, ...]) -> Node:
    # Keep the original table, captions, headers, footer and rich markup of already
    # observed rows. Virtual grid bodies can be nested behind scroll/spacer divs.
    identifiers = {id(row) for row in originals}
    first = id(originals[0])

    def replace_body(node: Node) -> Node:
        children: list[Node] = []
        for child in node.children:
            if id(child) == first:
                children.extend(rows)
            elif id(child) not in identifiers:
                children.append(replace_body(child))
        return with_children(node, tuple(children))

    return replace_body(table)


def _with_rows(table: Node, reading: TableReading) -> Node:
    originals = _visible_rows(table)
    by_index = {anchor.index: row for anchor, row in zip(reading.anchors, originals, strict=True)}
    if len(by_index) != len(originals):
        return table
    width = len(reading.anchors[0].cells)
    for row in reading.rows:
        if len(row.cells) != width or not any(cell.text for cell in row.cells):
            return table
        if row.index not in by_index:
            by_index[row.index] = _new_row(table, row, originals[0], reading.kind)
    if len(by_index) <= len(originals):
        return table
    updated = _insert(table, originals, tuple(by_index[key] for key in sorted(by_index)))
    if reading.kind == "loaded" and reading.total is not None:
        headers = sum(header_row(row) for row in table_rows(table))
        # The widget confirmed the size of this filtered, ordered result.
        updated = replace(
            updated, attrs={**updated.attrs, "aria-rowcount": str(reading.total + headers)}
        )
    return updated


def restore_rows(root: Node, readings: tuple[TableReading, ...]) -> Node:
    tables = tuple(node for node in walk(root) if is_table(node) and node.rect)
    replacements = {}
    for reading in readings:
        matches = tuple(table for table in tables if _matches(table, reading))
        if len(matches) == 1:
            replacements[id(matches[0])] = _with_rows(matches[0], reading)
    if not replacements:
        return root

    def apply(node: Node) -> Node:
        if id(node) in replacements:
            return replacements[id(node)]
        return with_children(node, tuple(apply(child) for child in node.children))

    return apply(root)
