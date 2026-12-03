"""GFM tables, expanding HTML spans without mutating content values."""

import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from itertools import groupby, takewhile

from hearth.engine.content import ContentNode, content_units, plain
from hearth.engine.table_columns import Cell, project

# Bound both sparse storage and the rectangular output, including duplicated long cells.
_MAX_GRID_CELLS = 4096
_MAX_EXPANDED_CHARS = 1_000_000


def _rows(node: ContentNode) -> list[ContentNode]:
    if node.tag == "tr":
        return [node]
    return [row for child in node.children if child.tag != "table" for row in _rows(child)]


def _section_cells(
    section: ContentNode, render: Callable[[ContentNode], str]
) -> list[list[tuple[str, str, str]]]:
    # Compare the emitted values (including links) and spans; a sortable header can have
    # extra presentation wrappers around the same labels as its footer copy (DataTables).
    return [
        [
            (render(c).strip(), c.attrs.get("colspan", "1"), c.attrs.get("rowspan", "1"))
            for c in row.children
            if c.tag in {"th", "td"}
        ]
        for row in _rows(section)
    ]


def _header_section(table: ContentNode) -> ContentNode | None:
    header = next((c for c in table.children if c.tag == "thead"), None)
    if header:
        return header
    # Native tables may put their column headings in the first ordinary row.
    first = next((c for c in table.children if c.tag in {"tr", "tbody"}), None)
    if first and first.tag == "tbody":
        first = next((c for c in first.children if c.tag == "tr"), None)
    cells = [c for c in first.children if c.tag in {"th", "td"}] if first else []
    return (
        first
        if cells
        and all(c.tag == "th" and c.attrs.get("scope") not in {"row", "rowgroup"} for c in cells)
        else None
    )


def _row_groups(
    node: ContentNode, render: Callable[[ContentNode], str]
) -> Iterator[list[ContentNode]]:
    implicit: list[ContentNode] = []
    for child in node.children:
        if child.tag in {"thead", "tbody", "tfoot"}:
            yield implicit
            implicit = []
            if (
                child.tag == "tfoot"
                and (header := _header_section(node))
                and not any(
                    n.tag == "table" for section in (header, child) for n in _descendants(section)
                )
                and _section_cells(child, render) == _section_cells(header, render)
            ):
                continue
            yield _rows(child)
        elif child.tag != "table":
            implicit.extend(_rows(child))
    yield implicit


def _span(value: str, maximum: int, *, zero: int = 1) -> int:
    try:
        number = int(value)
        return zero if number == 0 else max(1, min(maximum, number))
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


def _cell_text(cell: ContentNode, render: Callable[[ContentNode], str]) -> str:
    return re.sub(r"(?<!\\)\|", r"\\|", render(cell).strip()).replace("\n", "<br>")


def _source_table(rows: list[ContentNode], render: Callable[[ContentNode], str]) -> str:
    """Write a rectangular source table without allocating its expanded span grid."""
    width = sum(c.tag in {"td", "th"} for c in rows[0].children)
    if not width:
        return ""
    lines = []
    for row in rows:
        cells = [c for c in row.children if c.tag in {"td", "th"}]
        # A footnote can span an arbitrary width. GFM pads its single cell on the right.
        # All other cells must already correspond one-to-one to the source headings.
        note = len(cells) == 1 and _span(cells[0].attrs.get("colspan", "1"), 1000) >= width
        if any(c.attrs.get("rowspan", "1") != "1" for c in cells) or (
            not note
            and (len(cells) != width or any(c.attrs.get("colspan", "1") != "1" for c in cells))
        ):
            return ""
        lines.append("| " + " | ".join(_cell_text(c, render) for c in cells) + " |")
    lines.insert(1, "| " + " | ".join(["---"] * width) + " |")
    return "\n".join(lines)


def _grid(
    rows: list[ContentNode], remaining: list[int], render: Callable[[ContentNode], str]
) -> list[list[Cell | None]] | None:
    grid: dict[tuple[int, int], Cell | None] = {}
    width = expanded_chars = 0
    for y, row in enumerate(rows):
        x = 0
        for cell in row.children:
            if cell.tag not in {"td", "th"}:
                continue
            while (y, x) in grid:
                x += 1
            value = _cell_text(cell, render)
            cols = _span(cell.attrs.get("colspan", "1"), 1000)  # HTML's maximum colspan.
            # HTML rowspan zero covers the rest of this row group.
            row_span = _span(cell.attrs.get("rowspan", "1"), remaining[y], zero=remaining[y])
            width = max(width, x + cols)
            expanded_chars += len(value) * cols * row_span
            if width * len(rows) > _MAX_GRID_CELLS or expanded_chars > _MAX_EXPANDED_CHARS:
                return None
            heading = cell.tag == "th" or cell.attrs.get("role") in {"rowheader", "columnheader"}
            entry = Cell(value, y, y + row_span, heading) if value else None
            for dy in range(row_span):
                for dx in range(cols):
                    slot = y + dy, x + dx
                    # Malformed overlapping spans have no unambiguous column; keep the source rows.
                    if slot in grid:
                        return None
                    grid[slot] = entry
            x += cols
    return [[grid.get((y, x)) for x in range(width)] for y in range(len(rows))]


def _source_attrs(node: ContentNode) -> dict[str, str]:
    # Distillation adds these two measurements to every laid-out node.
    return {
        key: val
        for key, val in node.attrs.items()
        if key not in {"rendered-width", "rendered-height"}
    }


def _source_markup(node: ContentNode) -> ContentNode:
    return replace(
        node, attrs=_source_attrs(node), children=tuple(map(_source_markup, node.children))
    )


def _count_repeated_descriptions(
    rows: list[ContentNode], grid: list[list[Cell | None]]
) -> list[list[Cell | None]]:
    """Count a repeated paragraph authored under one merged label (USPSTF Clinician Summary).

    Equal measurements are still separate observations. Require a prose sentence and the
    same source markup (including links), as well as identity of the spanning label.
    """
    if not grid or len(grid[0]) != 2:
        return grid

    def description(y: int) -> int | tuple[Cell, str, ContentNode, dict[str, str]]:
        label, value = grid[y]
        if (
            not label
            or label.bottom - label.top < 2
            or not any(c.isalpha() for c in label.text)
            or not value
            or value.heading
            or (value.top, value.bottom) != (y, y + 1)
        ):
            return y
        cell = next(c for c in reversed(rows[y].children) if c.tag in {"td", "th"})
        text = plain(cell)
        if content_units(text) < 12 or not re.search(r"[.!?。\uff01\uff1f]", text):
            return y
        return label, value.text, _source_markup(cell), _source_attrs(rows[y])

    counted = grid.copy()
    for _, group in groupby(range(len(rows)), key=description):
        first, *repeats = group
        if repeats:
            label, value = grid[first]
            assert value is not None
            note = f" (Repeated in {len(repeats) + 1} source rows.)"
            counted[first] = [label, replace(value, text=value.text + note)]
            for y in repeats:
                counted[y] = [None, None]
    return counted


def table(node: ContentNode, render: Callable[[ContentNode], str]) -> str:
    groups = list(_row_groups(node, render))
    rows = [row for group in groups for row in group]
    if not rows:
        return ""
    if _layout(node, rows):
        return "\n\n".join(
            text for row in rows for c in row.children if (text := render(c).strip())
        )
    remaining = [count for group in groups for count in range(len(group), 0, -1)]
    grid = _grid(rows, remaining, render)
    if grid is None:
        return _source_table(rows, render) or _text_rows(rows, render)
    view = project(_count_repeated_descriptions(rows, grid))
    if not view.once:
        return ""
    depth = _header_depth(node, rows, view.once)
    top = 0
    if depth == 1:
        top, depth = _stub_header(view.once)
    width = len(view.once[0])
    # A column heading names its parents ("Group / Child"); a parent's column range alone
    # would leave two children with the same name indistinguishable.
    header = [_joined(column) for column in zip(*view.headings[top : top + depth], strict=True)]
    # A side-by-side diff pads the shorter side with one blank row per line (Hugging Face
    # commit pages: 202 blank rows for an added LICENSE); a blank row says nothing.
    body = [row for row in view.body[top + depth :] if any(row)]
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


_YEAR = re.compile(r"(?:19|20)\d{2}")


def _stub_header(cells: list[list[str]]) -> tuple[int, int]:
    """Where the header starts and how many rows it has, in a table without marked headings.

    A statement sets its periods in rows over an empty stub column, above the first labelled
    row. Read as body rows they leave a figure quoted alone without its period. A leading
    blank row is a spacer, not a heading.
    """
    top = next((y for y, row in enumerate(cells) if any(row)), 0)
    depth = 0
    for row in cells[top : top + _MAX_HEADER_ROWS]:
        # A year is a period label; any other number makes the row data.
        if row[0] or any(_number(v) and not _YEAR.fullmatch(v) for v in row):
            break
        depth += 1
    below = cells[top + depth] if top + depth < len(cells) else None
    # Without a labelled row underneath, the unlabelled rows may simply be the data.
    return (top, depth) if depth and below and below[0] else (top, 1)


def _joined(values: tuple[str, ...]) -> str:
    return " / ".join(dict.fromkeys(value for value in values if value))
