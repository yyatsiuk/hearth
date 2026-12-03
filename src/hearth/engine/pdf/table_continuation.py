"""Join a ruled table across consecutive pages with matching geometry and row typography."""

import re
from dataclasses import dataclass

from hearth.engine.pdf.outline import Item
from hearth.engine.pdf.structure import TextBlock
from hearth.engine.pdf.table_text import PdfTable, markdown_row

_Run = tuple[float, str]


@dataclass(frozen=True, slots=True)
class PageTables:
    first: PdfTable
    last: PdfTable
    before: tuple[_Run, ...]
    after: tuple[_Run, ...]
    margins: tuple[_Run, ...]
    height: float


def _runs(items: tuple[Item, ...]) -> tuple[_Run, ...]:
    runs = []
    for item in items:
        if not isinstance(item, TextBlock):
            return ((-1.0, ""),)  # A heading or another table separates these two grids.
        text = " ".join(item.text.split())
        if re.fullmatch(r"(?:Page\s+)?\d+(?:\s+(?:of\s*\d*|/\s*\d+))?", text, re.I):
            text = re.sub(r"\d+", "#", text)
        runs.append((item.bbox[1], text))
    return tuple(runs)


def page_edges(items: tuple[Item, ...], height: float) -> PageTables | None:
    indices = [i for i, item in enumerate(items) if isinstance(item, PdfTable)]
    if not indices:
        return None
    first, last = items[indices[0]], items[indices[-1]]
    assert isinstance(first, PdfTable) and isinstance(last, PdfTable)
    if not first.column_edges and not last.column_edges:
        return None
    before = _runs(items[: indices[0]])
    after = _runs(items[indices[-1] + 1 :])
    # Only material actually repeated at the same height on both pages counts as furniture.
    margins = tuple(
        run
        for item in (*items[:4], *items[-4:])
        if isinstance(item, TextBlock)
        for run in _runs((item,))
    )
    return PageTables(first, last, before, after, margins, height)


def _furniture(needed: tuple[_Run, ...], available: tuple[_Run, ...]) -> bool:
    return all(
        any(abs(top - other) <= 2 and text == name for other, name in available)
        for top, text in needed
    )


def _rows(previous: PageTables, current: PageTables, original: PdfTable) -> list[str]:
    a, b = previous.last, current.first
    if (
        original.unaligned_header_rows is not None
        or not a.column_edges
        or len(a.column_edges) != len(b.column_edges)
        or any(abs(x - y) > 2 for x, y in zip(a.column_edges, b.column_edges, strict=True))
        # A continuation leaves only the lower page margin and resumes near the next top.
        # Two same-size tables centered on separate pages are independent figures.
        or previous.height <= 0
        or current.height <= 0
        or a.bbox[3] < previous.height * 0.75
        or b.bbox[1] > current.height * 0.25
        or a.body_style != b.body_style
        or not _furniture(previous.after, current.margins)
        or not _furniture(current.before, previous.margins)
    ):
        return []
    lines = [markdown_row(cells) for cells in b.rows]
    if original.rows[0] == b.rows[0]:
        return lines[1:]
    # The continuation starts in the data font, distinct from the established header.
    # An unstyled first page with the same layout could be an unrelated table.
    if b.first_style == a.body_style and original.first_style != a.body_style:
        return lines
    return []


def join_continuations(
    pages: list[str], edges: list[PageTables | None], first_page: int
) -> list[str]:
    result = pages.copy()
    anchor = -1
    table = ""
    last_joined: PdfTable | None = None
    original: PdfTable | None = None
    for index in range(1, len(pages)):
        previous, current = edges[index - 1 : index + 1]
        if not previous or not current:
            continue
        if previous.last is not last_joined or original is None:
            anchor, original, table = index - 1, previous.last, previous.last.markdown()
        rows = _rows(previous, current, original)
        if not rows:
            continue
        old, separator, tail = result[anchor].rpartition(table)
        head, consumed, rest = result[index].partition(current.first.markdown())
        if not separator or not consumed:
            continue
        table += "\n" + "\n".join(rows)
        result[anchor] = old + table + tail
        # Keep the physical page marker and furniture; the note locates the moved rows.
        start = len(table.splitlines()) - 1 - len(rows)
        note = (
            f"<!-- table data rows {start}-{start + len(rows) - 1} on page {first_page + index} -->"
        )
        result[index] = head + note + rest
        last_joined = current.first
    return result
