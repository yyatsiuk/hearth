"""Join a ruled table across consecutive pages with matching geometry and row typography."""

import re
from dataclasses import dataclass, replace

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


_PAGE_NUMBER = re.compile(r"(?:Page\s+)?\d+(?:\s+(?:of\s*\d*|/\s*\d+))?", re.I)


def _run(top: float, text: str) -> _Run:
    text = " ".join(text.split())
    return (top, re.sub(r"\d+", "#", text) if _PAGE_NUMBER.fullmatch(text) else text)


def _runs(items: tuple[Item, ...]) -> tuple[_Run, ...]:
    runs = []
    for item in items:
        if not isinstance(item, TextBlock):
            return ((-1.0, ""),)  # A heading or another table separates these two grids.
        first, *rest = item.lines or (None,)
        below = "\n".join(line.text for line in rest)
        # A page number can be grouped with the paragraph below it; it is still furniture
        # (a regulation's page 69 against the bare "70" above the next page's rows).
        if (
            first is not None
            and below.strip()
            and _PAGE_NUMBER.fullmatch(" ".join(first.text.split()))
        ):
            runs.append(_run(first.bbox[1], first.text))
            runs.append(_run(rest[0].bbox[1], below))
        else:
            runs.append(_run(item.bbox[1], item.text))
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


def _adjoining(previous: PageTables, current: PageTables) -> bool:
    """The last table of one page and the first of the next share columns across the break."""
    a, b = previous.last, current.first
    return (
        bool(a.column_edges)
        and len(a.column_edges) == len(b.column_edges)
        and all(abs(x - y) <= 2 for x, y in zip(a.column_edges, b.column_edges, strict=True))
        # A continuation leaves only the lower page margin and resumes near the next top.
        # Two same-size tables centered on separate pages are independent figures.
        and previous.height > 0
        and current.height > 0
        and a.bbox[3] >= previous.height * 0.75
        and b.bbox[1] <= current.height * 0.25
        and _furniture(previous.after, current.margins)
        and _furniture(current.before, previous.margins)
    )


def _rows(previous: PageTables, current: PageTables, original: PdfTable) -> list[str]:
    a, b = previous.last, current.first
    if original.unaligned_header_rows is not None or not _adjoining(previous, current):
        return []
    lines = [markdown_row(cells) for cells in b.rows]
    # Rows that came without a header (a boxed rest of a row, or records under the page's
    # top rule) say so; only the table above can name their columns. Their font says
    # nothing: a row of symbols can be set in a symbol face.
    if b.unaligned_header_rows == 0:
        return lines
    if a.body_style != b.body_style:
        return []
    if original.rows[0] == b.rows[0]:
        return lines[1:]
    # The continuation starts in the data font, distinct from the established header.
    # An unstyled first page with the same layout could be an unrelated table.
    if b.first_style == a.body_style and original.first_style != a.body_style:
        return lines
    return []


def _header_alone(previous: PageTables, current: PageTables) -> bool:
    """A header row drawn alone at the foot of a page, its rows on the next page.

    A regulation started 11 of its tables on the last lines of a page: the boxed header had
    no rows under it, and the rows on the next page had no header (2026-12-20).
    """
    a, b = previous.last, current.first
    return (
        a.unaligned_header_rows == 0
        and len(a.rows) == 1
        and all(a.rows[0])
        and b.unaligned_header_rows is None
        and a.first_style != b.body_style
        and a.rows[0] != b.rows[0]
        and _adjoining(previous, current)
    )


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
        headed = not rows and original is previous.last and _header_alone(previous, current)
        if headed:
            rows = [markdown_row(cells) for cells in current.first.rows]
        if not rows:
            continue
        old, separator, tail = result[anchor].rpartition(table)
        head, consumed, rest = result[index].partition(current.first.markdown())
        if not separator or not consumed:
            continue
        if headed:
            # The lone header becomes the table's header; later pages continue under it.
            original = replace(
                original, unaligned_header_rows=None, body_style=current.first.body_style
            )
            table = original.markdown()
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
