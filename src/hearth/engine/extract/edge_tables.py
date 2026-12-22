"""Whether a table of links at the edge of a page is a side menu or the page's own list.

A table is as wide as its text, so on a page without a stylesheet every table is narrow and at
the left edge. Position alone made those look like a rail: a catalogue of 220 linked rows was
read as 11 words. A rail has the page's text beside it.
"""

from collections.abc import Iterator

from hearth.engine.snapshot.page import Node, Rect


def text_beside(table: Node, root: Node) -> bool:
    """Whether the page draws text level with the table and to one side of it."""
    box = table.rect
    return box is not None and any(_level_beside(rect, box) for rect in _text_rects(root, table))


def has_column_headings(table: Node) -> bool:
    """Whether the first row names two or more columns, as no menu does."""
    row = next(_rows(table), None)
    cells = [c for c in row.children if c.tag in {"th", "td"}] if row else []
    return len(cells) > 1 and all(cell.tag == "th" for cell in cells)


def _level_beside(rect: Rect, box: Rect) -> bool:
    level = rect.y < box.y + box.height and rect.y + rect.height > box.y
    return level and (rect.x >= box.x + box.width or rect.x + rect.width <= box.x)


def _text_rects(node: Node, without: Node) -> Iterator[Rect]:
    if node is without:
        return
    if node.tag == "#text" and node.text.strip() and node.rect and node.rect.width > 0:
        yield node.rect
    for child in node.children:
        yield from _text_rects(child, without)


def _rows(node: Node) -> Iterator[Node]:
    for child in node.children:
        if child.tag == "tr":
            yield child
        elif child.tag in {"thead", "tbody", "tfoot"}:
            yield from _rows(child)
