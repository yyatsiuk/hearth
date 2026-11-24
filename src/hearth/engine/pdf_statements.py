"""Find financial statement regions without relying on a caption or drawn borders."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from hearth.engine.pdf_frame import Bbox
from hearth.engine.pdf_open_tables import Grid, positioned_rows
from hearth.engine.pdf_statement_headers import PeriodHeader, period_header
from hearth.engine.pdf_statement_rows import CURRENCY_MARKS, Number, bands, figures, place
from hearth.engine.pdf_structure import Line, TextBlock, clean_text, monospaced

_PROSE_END = re.compile(r"^(?:\(?\d+\)|[†‡*])\s|[.!?]$")


@dataclass(frozen=True, slots=True)
class Statement:
    bbox: Bbox
    body_top: float
    rows: Grid
    lines: tuple[Line, ...]


@dataclass(frozen=True, slots=True)
class BodyRow:
    lines: tuple[Line, ...]
    label: str
    figures: tuple[Number, ...]


def _top(row: Sequence[Line]) -> float:
    return min(line.bbox[1] for line in row)


def _stub_end(header: PeriodHeader, row: Sequence[Line], size: float) -> float:
    # Currency marks can be printed at the left edge of the first money column.
    return header.columns[0].left - size * 2 if len(row) > 1 else header.columns[0].left


def _body(rows: list[list[Line]], end: int, header: PeriodHeader, size: float) -> Iterator[BodyRow]:
    previous = _top(rows[end])
    for row in rows[end + 1 :]:
        top = _top(row)
        if top - previous > size * 6:
            break
        stub = _stub_end(header, row, size)
        values = [line for line in row if line.bbox[0] >= stub]
        labels = [line for line in row if line.bbox[0] < stub]
        # A detached currency sign can sit to the left of the centered header's ink.
        if values and labels and labels[-1].text in CURRENCY_MARKS:
            values.insert(0, labels.pop())
        label = clean_text(" ".join(line.text for line in labels))
        if not values and (
            not re.search(r"[^\W\d_]", label)
            or _PROSE_END.search(label)
            or any(line.bbox[2] > header.columns[0].center for line in labels)
        ):
            break
        numbers = figures(values)
        if numbers is None:
            # Preserve the complete candidate in prose if ink inside it is unassignable.
            yield BodyRow(tuple(row), "", ())
            break
        if values and any(line.bbox[2] >= values[0].bbox[0] for line in labels):
            yield BodyRow(tuple(row), "", ())
            break
        yield BodyRow(tuple(row), label, numbers)
        previous = top


def _continues_label(a: BodyRow, b: BodyRow, size: float) -> bool:
    if not a.label or not b.label or a.label.endswith(":"):
        return False
    # A lower-case continuation on the same left edge can use normal line spacing.
    return (
        b.label[0].islower()
        and abs(a.lines[0].bbox[0] - b.lines[0].bbox[0]) <= size * 0.25
        and _top(b.lines) - _top(a.lines) <= size * 1.55
    )


def _wrapped(rows: list[BodyRow], size: float) -> list[BodyRow]:
    """Attach nearby stub lines when the adjacent amount baseline owns the wrap."""
    attached: dict[int, int] = {}
    for i, row in enumerate(rows):
        if not row.label or row.figures or row.label.endswith(":"):
            continue
        neighbors = [
            j
            for j in (i - 1, i + 1)
            if 0 <= j < len(rows)
            and rows[j].figures
            and (
                _continues_label(rows[min(i, j)], rows[max(i, j)], size)
                or (
                    abs(_top(rows[j].lines) - _top(row.lines)) <= size * 1.15
                    and (
                        not rows[j].label
                        or (j > i and rows[j].lines[0].bbox[0] >= row.lines[0].bbox[0])
                    )
                )
            )
        ]
        if len(neighbors) == 1:
            attached[i] = neighbors[0]
    result = []
    for i, row in enumerate(rows):
        if i in attached:
            continue
        parts = [rows[j] for j in (i - 1, i, i + 1) if j == i or attached.get(j) == i]
        lines = tuple(line for part in parts for line in part.lines)
        label = clean_text("\n".join(part.label for part in parts if part.label))
        result.append(BodyRow(lines, label, row.figures))
    return result


def _statement(
    rows: list[list[Line]], end: int, header: PeriodHeader, size: float
) -> Statement | None:
    body = _wrapped(list(_body(rows, end, header, size)), size)
    if any(not (row.label or row.figures) for row in body):
        return None
    while body and not body[-1].figures:
        body.pop()  # A trailing caption or note belongs to the surrounding prose.
    if not (edges := bands(header.columns, [row.figures for row in body], size)):
        return None
    grid = [("", *(column.text for column in header.columns))]
    for row in body:
        if not (values := place(row.figures, header.columns, edges, size)):
            return None
        grid.append((row.label, *values))
    lines = (*header.lines, *(line for row in body for line in row.lines))
    if any(monospaced(s.font, s.flags) for line in lines for s in line.spans):
        return None
    box = (
        min(line.bbox[0] for line in lines),
        min(line.bbox[1] for line in lines),
        max(line.bbox[2] for line in lines),
        max(line.bbox[3] for line in lines),
    )
    return Statement(box, _top(body[0].lines), tuple(grid), lines)


def statements(blocks: tuple[TextBlock, ...], size: float) -> Iterator[Statement]:
    rows = positioned_rows([line for block in blocks for line in block.lines], size)
    headers = [
        (i, header) for i in range(len(rows) - 2) if (header := period_header(rows, i, size))
    ]
    bottom = 0.0
    for j, (i, header) in enumerate(headers):
        if _top(rows[header.start]) <= bottom:
            continue
        stop = headers[j + 1][1].start if j + 1 < len(headers) else len(rows)
        if stop > i and (statement := _statement(rows[:stop], i, header, size)):
            bottom = statement.bbox[3]
            yield statement
