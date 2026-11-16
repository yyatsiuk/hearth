"""GFM tables, expanding HTML spans without mutating content values."""

import re
from collections.abc import Callable, Iterator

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
    lines = [
        "| " + " | ".join(grid.get((y, x), "") for x in range(width)) + " |" for y in range(height)
    ]
    lines.insert(1, "| " + " | ".join("---" for _ in range(width)) + " |")
    return "\n".join(lines)
