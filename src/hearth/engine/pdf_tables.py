"""Tables whose rows are separated by drawn rules, read cell by cell from positioned text.

A generic table finder (PyMuPDF's find_tables, measured before the move to PDFium) finds no
table in RFC 9110 (its cells paint only their own border pieces, without inner vertical
lines) and its text strategy splits words mid-cell, so this module reads the rule grid
itself. When edges are missing, positioned text must independently establish the columns.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise

from hearth.engine.pdf_frame import Bbox
from hearth.engine.pdf_open_tables import divided_header, open_grid
from hearth.engine.pdf_shapes import Shape
from hearth.engine.pdf_statements import statements
from hearth.engine.pdf_structure import Line, TextBlock, clean_text
from hearth.engine.pdf_table_regions import caption_kind, captions, text_regions

_THIN = 3.0  # A filled rectangle at most this thick is a drawn rule.
_SNAP = 2.0  # Rule ends and breaks within this distance are the same position.
_MIN_RULE = 12.0  # Shorter strokes are glyph decoration, not table rules.
_MAX_ROW_BODIES = 12  # A row taller than this many body sizes is a framed passage, not a row.

_WORD = re.compile(r"[^\W\d_]{2,}")


@dataclass(frozen=True, slots=True)
class PdfTable:
    bbox: Bbox
    rows: tuple[tuple[str, ...], ...]

    @property
    def top(self) -> float:
        return self.bbox[1]

    def markdown(self) -> str:
        def row(cells: tuple[str, ...]) -> str:
            return "| " + " | ".join(cell.replace("|", r"\|") for cell in cells) + " |"

        header, *body = self.rows
        divider = "| " + " | ".join("---" for _ in header) + " |"
        return "\n".join([row(header), divider, *(row(cells) for cells in body)])


@dataclass(frozen=True, slots=True)
class _Rule:
    x0: float
    x1: float
    y: float
    breaks: tuple[float, ...] = ()  # Where border pieces of adjacent cells meet.


@dataclass(frozen=True, slots=True)
class _Vertical:
    x: float
    y0: float
    y1: float


def _thin(box: Bbox) -> bool:
    return min(box[2] - box[0], box[3] - box[1]) <= _THIN


def _edges(shape: Shape) -> Iterable[Bbox]:
    if not shape.stroked:
        # Fill-only paths count only as thin bars; wide fills are backgrounds and shading.
        if _thin(shape.bbox):
            yield shape.bbox
            return
        yield from (rect for rect in shape.rects if _thin(rect))
        return
    yield from shape.lines
    for x0, y0, x1, y1 in shape.rects:
        if _thin((x0, y0, x1, y1)):
            yield (x0, y0, x1, y1)
        else:
            yield from ((x0, y0, x1, y0), (x0, y1, x1, y1))
            yield from ((x0, y0, x0, y1), (x1, y0, x1, y1))


def _segments(
    drawings: Sequence[Shape],
) -> tuple[list[tuple[float, float, float]], list[_Vertical]]:
    flat: set[tuple[float, float, float]] = set()
    upright: set[_Vertical] = set()
    for path in drawings:
        for x0, y0, x1, y1 in _edges(path):
            left, right, top, bottom = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
            if right - left >= _MIN_RULE and bottom - top <= _THIN:
                flat.add((round(left, 1), round(right, 1), round((top + bottom) / 2, 1)))
            elif bottom - top >= _MIN_RULE and right - left <= _THIN:
                upright.add(_Vertical(round((left + right) / 2, 1), top, bottom))
    return sorted(flat, key=lambda s: (s[2], s[0])), sorted(upright, key=lambda v: v.x)


def _rules(flat: list[tuple[float, float, float]]) -> list[_Rule]:
    """Join collinear border pieces into rules, remembering where the pieces meet."""
    rows: list[list[tuple[float, float, float]]] = []
    for segment in flat:
        if rows and segment[2] - rows[-1][0][2] <= _SNAP:
            rows[-1].append(segment)
        else:
            rows.append([segment])
    rules: list[_Rule] = []
    for row in rows:
        y = row[0][2]
        current: list[tuple[float, float, float]] = []
        for segment in sorted(row):
            if current and segment[0] > max(s[1] for s in current) + _SNAP:
                rules.append(_joined(current, y))
                current = []
            current.append(segment)
        rules.append(_joined(current, y))
    return rules


def _joined(pieces: list[tuple[float, float, float]], y: float) -> _Rule:
    x0, x1 = min(p[0] for p in pieces), max(p[1] for p in pieces)
    ends = {round(e, 0) for p in pieces for e in p[:2]}
    breaks = tuple(sorted(e for e in ends if x0 + _SNAP < e < x1 - _SNAP))
    return _Rule(x0, x1, y, breaks)


def _continues(last: _Rule, rule: _Rule, body: float) -> bool:
    gap = rule.y - last.y
    same_extent = max(abs(last.x0 - rule.x0), abs(last.x1 - rule.x1)) <= _SNAP
    return same_extent and gap > _SNAP and gap <= body * _MAX_ROW_BODIES


def _stacks(rules: list[_Rule], body: float) -> list[list[_Rule]]:
    """Rules of equal extent stacked within one row height of each other."""
    stacks: list[list[_Rule]] = []
    for rule in rules:
        home = next((stack for stack in stacks if _continues(stack[-1], rule, body)), None)
        if home is None:
            stacks.append([rule])
        else:
            home.append(rule)
    return [stack for stack in stacks if len(stack) >= 3]


def _columns(stack: list[_Rule], verticals: list[_Vertical]) -> tuple[float, ...]:
    x0, x1 = stack[0].x0, stack[0].x1
    shortest = min(b.y - a.y for a, b in pairwise(stack))
    votes = [x for rule in stack for x in rule.breaks]
    # A vertical rule crossing at least one whole row is a column edge (fully ruled grids).
    votes += [
        v.x
        for v in verticals
        if x0 + _SNAP < v.x < x1 - _SNAP
        and v.y0 <= stack[-1].y + _SNAP
        and v.y1 >= stack[0].y - _SNAP
        and v.y1 - v.y0 >= shortest - _SNAP
    ] * 2
    clusters: list[list[float]] = []
    for x in sorted(votes):
        if clusters and x - clusters[-1][-1] <= _SNAP:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    # One stray piece end is noise; an edge must recur across rules or be a drawn line.
    return tuple(sum(c) / len(c) for c in clusters if len(c) >= 2)


def _cells(
    lines: list[Line], stack: list[_Rule], edges: tuple[float, ...]
) -> tuple[tuple[str, ...], ...]:
    grid: list[list[list[str]]] = [
        [[] for _ in range(len(edges) + 1)] for _ in range(len(stack) - 1)
    ]
    for line in sorted(lines, key=lambda line: (line.bbox[1], line.bbox[0])):
        middle = (line.bbox[1] + line.bbox[3]) / 2
        row = next(i for i in range(len(stack) - 1) if middle < stack[i + 1].y)
        parts: dict[int, str] = {}
        for span in line.spans:
            column = sum(span.bbox[0] + 1 > edge for edge in edges)
            parts[column] = parts.get(column, "") + span.text
        for column, text in parts.items():
            grid[row][column].append(text)
    return tuple(
        tuple(clean_text("\n".join(cell)) for cell in row)
        for row in grid
        if any("".join(cell).strip() for cell in row)
    )


def _plausible(rows: tuple[tuple[str, ...], ...]) -> bool:
    if len(rows) < 2:
        return False
    header = rows[0]
    # Boxes in figures leave whole columns empty (pdf-bitcoin, pdf-gfs); a real column has a
    # header or is filled in at least half of its rows (RFC 9110's sparse "Comments" column).
    filled = all(
        header[column] or 2 * sum(bool(row[column]) for row in rows) >= len(rows)
        for column in range(len(header))
    )
    # Chart gridlines enclose only axis numbers (pdf-mapreduce); a table carries words.
    worded = any(_WORD.search(cell) for row in rows for cell in row)
    return filled and worded


def _inside(line: Line, box: Bbox) -> bool:
    x = (line.bbox[0] + line.bbox[2]) / 2
    y = (line.bbox[1] + line.bbox[3]) / 2
    return box[0] <= x <= box[2] and box[1] < y < box[3]


def _without(block: TextBlock, boxes: list[Bbox], claimed: set[int]) -> TextBlock | None:
    kept = tuple(
        line
        for line in block.lines
        if id(line) not in claimed and not any(_inside(line, b) for b in boxes)
    )
    if len(kept) == len(block.lines):
        return block
    if not kept:
        return None
    bbox = (
        min(line.bbox[0] for line in kept),
        min(line.bbox[1] for line in kept),
        max(line.bbox[2] for line in kept),
        max(line.bbox[3] for line in kept),
    )
    return TextBlock(bbox=bbox, lines=kept)


def _overlaps(a: Bbox, b: Bbox) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _unruled(
    blocks: tuple[TextBlock, ...],
    occupied: Sequence[Bbox],
    rules: list[_Rule],
    labels: Sequence[tuple[Bbox, str]],
    body: float,
) -> Iterable[PdfTable]:
    claimed = list(occupied)
    for region, column_major in text_regions(blocks, labels, body):
        if sum(len(b.lines) for b in region) < 6:
            continue  # At least two pieces each for the header and two data rows.
        box = (
            min(b.bbox[0] for b in region),
            min(b.bbox[1] for b in region),
            max(b.bbox[2] for b in region),
            max(b.bbox[3] for b in region),
        )
        # Drawing paths through the text signal a plot or diagram; ruled grids were handled first.
        if any(_overlaps(box, other) for other in claimed):
            continue
        ids = {id(b) for b in region}
        if any(
            id(b) not in ids and any(_inside(line, box) for line in b.lines)
            for b in blocks
            if _overlaps(b.bbox, box)
        ):
            continue  # Removing the rectangle would swallow text drawn by another block.
        caption = caption_kind(box, labels, body)
        if caption.startswith("fig"):
            continue
        lines = [line for b in region for line in b.lines]
        # A lone separator under the header is enough to locate it within a text grid.
        dividers = [
            r.y
            for r in rules
            if r.x0 <= box[0] + _SNAP and r.x1 >= box[2] - _SNAP and box[1] < r.y < box[3]
        ]
        divider = min(dividers, default=None)
        rows = open_grid(
            lines, body, divider=divider, captioned=caption == "table", column_major=column_major
        )
        if rows:
            claimed.append(box)
            yield PdfTable(box, rows)


def _horizontal_grid(
    lines: list[Line],
    box: Bbox,
    drawings: Sequence[Shape],
    rules: list[_Rule],
    divider: float,
    caption: str,
    body: float,
) -> tuple[tuple[str, ...], ...]:
    # Plotted bars, curves and axes can share baselines with numeric legends.
    if caption.startswith("fig") or any(
        s.bbox[3] - s.bbox[1] > _THIN and s.bbox[2] - s.bbox[0] > _THIN and _overlaps(box, s.bbox)
        for s in drawings
    ):
        return ()
    # A row crossing the frame edge can be prose in an adjacent page column.
    if any(line.bbox[0] < box[0] - _SNAP or line.bbox[2] > box[2] + _SNAP for line in lines):
        return ()
    bars = [
        (r.x0, r.x1, r.y)
        for r in rules
        if box[0] <= r.x0 < r.x1 <= box[2] and box[1] < r.y < divider
    ]
    return open_grid(lines, body, divider=divider, rules=bars, captioned=caption == "table")


def page_tables(
    drawings: Sequence[Shape], blocks: tuple[TextBlock, ...], body: float
) -> tuple[tuple[PdfTable, ...], tuple[TextBlock, ...]]:
    """Tables found on the page, and the page's text blocks with the table text removed."""
    flat, verticals = _segments(drawings)
    labels = captions(blocks)
    financial = tuple(
        statement
        for statement in statements(blocks, body)
        if not caption_kind(statement.bbox, labels, body).startswith("fig")
    )
    tables: list[PdfTable] = []
    rules = _rules(flat)
    occupied = [s.bbox for s in drawings if s.bbox[3] - s.bbox[1] > _THIN]
    occupied.extend(statement.bbox for statement in financial)
    for stack in _stacks(rules, body):
        edges = _columns(stack, verticals)
        box = (stack[0].x0, stack[0].y, stack[0].x1, stack[-1].y)
        if any(_overlaps(box, statement.bbox) for statement in financial):
            continue
        lines = [line for block in blocks for line in block.lines if _inside(line, box)]
        if not edges:
            # When text columns start immediately above the first rule, it separates rows
            # rather than bounding the table. Let the text region include that leading row.
            above = (box[0], box[1] - body, box[2], box[1])
            if sum(_inside(line, above) for block in blocks for line in block.lines) >= 2:
                continue
        occupied.append(box)
        if edges:
            # Borders may divide whole groups. If independent fields recur inside one, abstain.
            if divided_header(lines, edges, stack[1].y, body):
                continue
            rows = _cells(lines, stack, edges)
        else:
            caption = caption_kind(box, labels, body)
            rows = _horizontal_grid(lines, box, drawings, rules, stack[1].y, caption, body)
        if _plausible(rows):
            tables.append(PdfTable(box, rows))
    tables.extend(_unruled(blocks, occupied, rules, labels, body))
    boxes = [table.bbox for table in tables]
    claimed = {id(line) for statement in financial for line in statement.lines}
    kept = tuple(part for block in blocks if (part := _without(block, boxes, claimed)) is not None)
    # Captions and units can share the date baseline. Order the table at its first body row.
    tables.extend(
        PdfTable((s.bbox[0], s.body_top, s.bbox[2], s.bbox[3]), s.rows) for s in financial
    )
    return tuple(tables), kept
