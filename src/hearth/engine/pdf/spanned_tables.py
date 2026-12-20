"""Ruled numeric tables with internal row or column spans.

Use the printed partial rules to recover subrows. A value inside a vertically merged
cell applies to each record it spans, while an empty ruled cell stays empty.
"""

import re
from bisect import bisect_right
from collections.abc import Sequence
from itertools import pairwise
from typing import TYPE_CHECKING

from hearth.engine.pdf.frame import Bbox
from hearth.engine.pdf.open_tables import positioned_rows
from hearth.engine.pdf.structure import Line, clean_text
from hearth.engine.pdf.table_text import PdfTable

if TYPE_CHECKING:
    from hearth.engine.pdf.tables import _Rule, _Vertical

_TOL = 2.0


def _has_edge(rules: Sequence["_Rule"], left: float, right: float, y: float) -> bool:
    return any(abs(r.y - y) <= _TOL and r.x0 <= left + _TOL and r.x1 >= right - _TOL for r in rules)


def _cell_text(
    lines: list[Line], xs: tuple[float, ...], active: list[int], size: float
) -> list[str] | None:
    groups: list[list[str]] = [[] for _ in xs[:-1]]
    boundaries = [xs[i] for i in active]
    # Pieces of one printed line differ in top by a letter's height; read by printed row.
    for line in (line for row in positioned_rows(lines, size) for line in row):
        pieces: dict[int, str] = {}
        for span in line.spans:
            left, _, right, _ = span.bbox
            middle = (left + right) / 2
            col = bisect_right(boundaries, middle) - 1
            if not 0 <= col < len(active) - 1:
                if span.text.strip():
                    return None
                continue
            start, end = active[col : col + 2]
            # A full-width parenthesis can hang slightly over the rule bounding a label.
            if span.text.strip() and (left < xs[start] - size / 2 or right > xs[end] + size / 2):
                return None
            pieces[start] = pieces.get(start, "") + span.text
        for col, text in pieces.items():
            if text.strip():
                groups[col].append(text.strip())
    return [clean_text("\n".join(parts)) for parts in groups]


def _columns(xs: tuple[float, ...], verticals: Sequence["_Vertical"], middle: float) -> list[int]:
    return [
        i
        for i, x in enumerate(xs)
        if i in (0, len(xs) - 1)
        or any(abs(v.x - x) <= _TOL and v.y0 - _TOL < middle < v.y1 + _TOL for v in verticals)
    ]


def _fill_spans(
    body: list[list[str]], ys: list[float], xs: tuple[float, ...], rules: list["_Rule"]
) -> bool:
    for col, (left, right) in enumerate(pairwise(xs)):
        start = 0
        for stop in range(1, len(body) + 1):
            if stop == len(body) or _has_edge(rules, left, right, ys[stop]):
                values = [row[col] for row in body[start:stop] if row[col]]
                if len(values) > 1:
                    return False  # Two records share this band; no uniquely shared amount.
                value = next(iter(values), "")
                for row in body[start:stop]:
                    row[col] = value
                start = stop
    return True


def _printed_rows(
    xs: tuple[float, ...],
    ys: list[float],
    ink: list[list[Line]],
    verticals: Sequence["_Vertical"],
    depth: int,
    size: float,
) -> tuple[list[list[str]], list[list[str]]] | None:
    headers: list[list[str]] = [[] for _ in xs[:-1]]
    rows = []
    for i, (top, bottom) in enumerate(pairwise(ys)):
        active = _columns(xs, verticals, (top + bottom) / 2)
        if i == depth - 1:
            # The lowest set of labels names the data columns. A dashed divider may
            # stop above their labels (as in a statistical table with grouped periods).
            active = list(range(len(xs)))
        values = _cell_text(ink[i], xs, active, size)
        if values is None:
            return None
        if i >= depth:
            # Markdown has no colspan. A shared body value cannot be attributed solely
            # to the first named child. A blank corner with nested row labels is handled below.
            if any(
                right > left + 1 and values[left] and any(headers[left:right])
                for left, right in pairwise(active)
            ):
                return None
            rows.append(values)
            continue
        for left, right in pairwise(active):
            if value := values[left]:
                for col in range(left, right):
                    headers[col].append(value)
    return headers, rows


def spanned_table(
    box: Bbox,
    full: list["_Rule"],
    edges: tuple[float, ...],
    all_rules: list["_Rule"],
    verticals: Sequence["_Vertical"],
    lines: list[Line],
    size: float,
) -> PdfTable | None:
    xs = (box[0], *edges, box[2])
    if len(xs) < 4 or len(xs) > 64:
        return None
    # Partial rules must start/end on actual grid edges, never on underlined words.
    rules = [
        r
        for r in all_rules
        if box[1] <= r.y <= box[3]
        and any(abs(x - r.x0) <= _TOL for x in xs)
        and any(abs(x - r.x1) <= _TOL for x in xs)
    ]
    ys = sorted({r.y for r in rules})
    # A snapped rule with unmatched ends cannot establish the header depth.
    depth = next((i for i, y in enumerate(ys) if y == full[1].y), 0)
    if depth < 2 or depth > 3 or len(ys) <= len(full) + depth - 1:
        return None  # Require a split header and rows divided across only part of the grid.
    if len(ys) * len(xs) > 8192 or not all(
        any(abs(v.x - x) <= _TOL and v.y0 <= y + _TOL <= v.y1 + _TOL for v in verticals)
        for x in (xs[0], xs[-1])
        for y in ((a + b) / 2 for a, b in pairwise(ys))
    ):
        return None
    return _read_records(xs, ys, depth, rules, verticals, lines, size)


def _read_records(
    xs: tuple[float, ...],
    ys: list[float],
    depth: int,
    rules: list["_Rule"],
    verticals: Sequence["_Vertical"],
    lines: list[Line],
    size: float,
) -> PdfTable | None:
    box = (xs[0], ys[0], xs[-1], ys[-1])
    ink: list[list[Line]] = [[] for _ in ys[:-1]]
    for line in lines:
        i = bisect_right(ys, (line.bbox[1] + line.bbox[3]) / 2) - 1
        if line.text and 0 <= i < len(ink):
            ink[i].append(line)
    # Panel frames can enclose prose; require multiple measured figures in multiple rows.
    if (
        sum(
            sum(bool(re.match(r"[£$€(+-]?\d", line.text)) for line in row) >= 2
            for row in ink[depth:]
        )
        < 2
    ):
        return None
    printed = _printed_rows(xs, ys, ink, verticals, depth, size)
    if printed is None or not _fill_spans(printed[1], ys[depth:], xs, rules):
        # Borders still establish the records even when text crosses an unknown column.
        rows = tuple(
            tuple(line.text for line in sorted(row, key=lambda line: (line.bbox[0], line.bbox[1])))
            for row in ink
        )
        return PdfTable(box, rows, depth)
    header, body = printed
    if not any(len(parts) >= 2 for parts in header):
        return None
    names = [" / ".join(parts) for parts in header]
    # Nested row labels have a shared blank corner. Print the group with each sublabel.
    stubs = next((i for i, name in enumerate(names) if name), len(names))
    if stubs > 1:
        body = [[" ".join(filter(None, r[:stubs])), *r[stubs:]] for r in body]
        names = ["", *names[stubs:]]
    return PdfTable(box, (tuple(names), *(tuple(row) for row in body)))
