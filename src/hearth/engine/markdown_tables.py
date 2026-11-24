"""GFM tables, expanding HTML spans without mutating content values."""

import re
from collections.abc import Callable, Iterator
from itertools import takewhile

from hearth.engine.content import ContentNode

# Bound both sparse storage and the rectangular output, including duplicated long cells.
_MAX_GRID_CELLS = 4096
_MAX_EXPANDED_CHARS = 1_000_000


def _rows(node: ContentNode) -> list[ContentNode]:
    if node.tag == "tr":
        return [node]
    return [row for child in node.children if child.tag != "table" for row in _rows(child)]


def _span(value: str) -> int:
    try:
        return max(1, min(100, int(value)))
    except ValueError:
        return 1


def _descendants(node: ContentNode) -> Iterator[ContentNode]:
    for child in node.children:
        yield child
        yield from _descendants(child)


def _layout(node: ContentNode, rows: list[ContentNode]) -> bool:
    if node.attrs.get("role") in {"presentation", "none"}:
        return True
    if any(n.tag in {"th", "caption"} for n in _descendants(node)):
        return False
    # Older articles use nested and single-cell tables for layout (article-pg-startupideas).
    return any(n.tag == "table" for n in _descendants(node)) or all(
        sum(c.tag == "td" for c in row.children) <= 1 for row in rows
    )


def _text_rows(rows: list[ContentNode], render: Callable[[ContentNode], str]) -> str:
    return "\n\n".join(
        " ".join(render(cell).strip() for cell in row.children if cell.tag in {"td", "th"})
        for row in rows
    )


def table(node: ContentNode, render: Callable[[ContentNode], str]) -> str:
    rows = _rows(node)
    if not rows:
        return ""
    if _layout(node, rows):
        return "\n\n".join(
            text for row in rows for c in row.children if (text := render(c).strip())
        )
    grid: dict[tuple[int, int], str] = {}
    width = expanded_chars = 0
    for y, row in enumerate(rows):
        x = 0
        for cell in row.children:
            if cell.tag not in {"td", "th"}:
                continue
            while (y, x) in grid:
                x += 1
            value = re.sub(r"(?<!\\)\|", r"\\|", render(cell).strip()).replace("\n", "<br>")
            cols = _span(cell.attrs.get("colspan", "1"))
            row_span = min(_span(cell.attrs.get("rowspan", "1")), len(rows) - y)
            width = max(width, x + cols)
            expanded_chars += len(value) * cols * row_span
            if width * len(rows) > _MAX_GRID_CELLS or expanded_chars > _MAX_EXPANDED_CHARS:
                return _text_rows(rows, render)
            for dy in range(row_span):
                for dx in range(cols):
                    grid[y + dy, x + dx] = value
            x += cols
    if not grid:
        return ""
    width = max(x for _, x in grid) + 1
    height = max(y for y, _ in grid) + 1
    cells = [[grid.get((y, x), "") for x in range(width)] for y in range(height)]
    depth = _header_depth(node, rows, cells)
    header = [_joined([row[x] for row in cells[:depth]]) for x in range(width)]
    # A side-by-side diff pads the shorter side with one blank row per line (Hugging Face
    # commit pages: 202 blank rows for an added LICENSE); a blank row says nothing.
    body = [row for row in cells[depth:] if any(row)]
    lines = [header, ["---"] * width, *body]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


_MAX_HEADER_ROWS = 3
# A single rule (\midrule, \hline) or a double one (\hline\hline) above a cell.
_RULES = frozenset({"ltx_border_t", "ltx_border_tt"})


def _ruled(row: ContentNode) -> bool:
    cells = [cell for cell in row.children if cell.tag in {"td", "th"}]
    return bool(cells) and all(
        _RULES.intersection(cell.attrs.get("class", "").split()) for cell in cells
    )


def _number(value: str) -> bool:
    # Results carry marks and emphasis: "85.3\*", "**85.3**", "$0.480$", ".516", "85.3±0.2".
    return value.lstrip("*_$+-\\(. ")[:1].isdigit()


def _header_depth(node: ContentNode, rows: list[ContentNode], cells: list[list[str]]) -> int:
    """How many leading rows are the header of a grid or a ruled LaTeXML table.

    LaTeXML marks a booktabs rule on the cells below it, so the rows above the first row
    ruled across its whole width are the header (arXiv 2405.07920 Table 1: a group row over
    a column row). Its own `<thead>` guess is not used: it takes the first data row for a
    header in arXiv 2508.07050 Table 4. Rows are joined only when they read as one header:
    some cell is blank or spans columns, and none below the first row is a number.
    """
    if node.attrs.get("role") in {"grid", "treegrid", "table"}:
        labeled = takewhile(
            lambda row: (
                row.children
                and all(cell.attrs.get("role") == "columnheader" for cell in row.children)
            ),
            rows[:_MAX_HEADER_ROWS],
        )
        return max(1, sum(1 for _ in labeled))
    if "ltx_tabular" not in node.attrs.get("class", "").split():
        return 1
    first = next((y for y in range(1, len(rows)) if _ruled(rows[y])), 1)
    if first > _MAX_HEADER_ROWS or first > len(cells):
        return 1
    head = cells[:first]
    partial = any(not value for row in head for value in row) or len(set(head[0])) < len(head[0])
    labels = not any(_number(value) for row in head[1:] for value in row)
    return first if partial and labels else 1


def _joined(values: list[str]) -> str:
    return " / ".join(dict.fromkeys(value for value in values if value))
