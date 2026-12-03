"""Some pages put their entire data table in a nominally complementary landmark."""

from collections import Counter

from hearth.engine.extract.drawn_tables import header_row, row_cells, table_rows
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk


def _record_width(row: Node, columns: int) -> int:
    cells = tuple(row_cells(row))
    width = len(cells)
    # Multi-column page layouts put independent panels or lists inside their cells.
    if width < 2 or any(
        n.tag in {"article", "section", "form", "ul", "ol", "nav", "h1", "h2", "h3", "table"}
        for cell in cells
        for n in walk(cell)
    ):
        return 0
    # Navigation tables arrange links. A record has values of its own; with marked
    # column headers, a linked row name and a single unlinked value suffice.
    values = sum(
        bool(text_content(cell).strip()) and not any(n.tag == "a" for n in walk(cell))
        for cell in cells
    )
    return width if values >= (1 if width == columns else 2) else 0


def table_landmark(root: Node) -> Node | None:
    """The aside holding a majority of the visible text in a single record table."""
    total = None
    for aside in walk(root):
        if aside.tag != "aside" and aside.attrs.get("role") != "complementary":
            continue
        for table in walk(aside):
            if table.tag != "table" or table.attrs.get("role") in {"presentation", "none"}:
                continue
            if total is None:
                total = len("".join(text_content(root).split()))
            if len("".join(text_content(table).split())) * 2 <= total:
                continue
            # Nested tables lay out independent blocks. Only the inner records count.
            if any(n is not table and n.tag == "table" for n in walk(table)):
                continue
            rows = tuple(table_rows(table))
            columns = len(tuple(row_cells(rows[0]))) if rows and header_row(rows[0]) else 0
            data = rows[1:] if columns else rows
            widths = Counter(_record_width(row, columns) for row in data)
            if any(width and count >= 2 for width, count in widths.items()):
                return aside
    return None
