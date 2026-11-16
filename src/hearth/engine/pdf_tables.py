"""Tables whose rows are separated by drawn rules, read cell by cell from positioned text.

A generic table finder (PyMuPDF's find_tables, measured before the move to PDFium) finds no
table in RFC 9110 (its cells paint only their own border pieces, without inner vertical
lines) and its text strategy splits words mid-cell, so this module reads the rule grid
itself. Only ruled grids qualify: prose never draws one.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise

from hearth.engine.pdf_frame import Bbox
from hearth.engine.pdf_shapes import Shape
from hearth.engine.pdf_structure import Line, TextBlock, clean_text

_THIN = 3.0  # A filled rectangle at most this thick is a drawn rule.
_SNAP = 2.0  # Rule ends and breaks within this distance are the same position.
_MIN_RULE = 12.0  # Shorter strokes are glyph decoration, not table rules.
_MAX_ROW_BODIES = 12  # A row taller than this many body sizes is a framed passage, not a row.

_WORD = re.compile(r"[^\W\d_]{2,}")


@dataclass(frozen=True, slots=True)
class RuledTable:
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


def _without(block: TextBlock, boxes: list[Bbox]) -> TextBlock | None:
    kept = tuple(line for line in block.lines if not any(_inside(line, b) for b in boxes))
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


def ruled_tables(
    drawings: Sequence[Shape], blocks: tuple[TextBlock, ...], body: float
) -> tuple[tuple[RuledTable, ...], tuple[TextBlock, ...]]:
    """Tables found on the page, and the page's text blocks with the table text removed."""
    flat, verticals = _segments(drawings)
    tables: list[RuledTable] = []
    for stack in _stacks(_rules(flat), body):
        edges = _columns(stack, verticals)
        if not edges:
            continue  # Rules with no column edges frame prose; they are not a table.
        box = (stack[0].x0, stack[0].y, stack[0].x1, stack[-1].y)
        lines = [line for block in blocks for line in block.lines if _inside(line, box)]
        rows = _cells(lines, stack, edges)
        if _plausible(rows):
            tables.append(RuledTable(box, rows))
    boxes = [table.bbox for table in tables]
    kept = tuple(part for block in blocks if (part := _without(block, boxes)) is not None)
    return tuple(tables), kept


def place_tables(
    blocks: tuple[TextBlock, ...], tables: tuple[RuledTable, ...]
) -> tuple[TextBlock | RuledTable, ...]:
    """Insert each table before the first block below it in the same column."""
    placed: list[TextBlock | RuledTable] = list(blocks)
    for table in sorted(tables, key=lambda t: t.top):
        x0, _, x1, _ = table.bbox
        index = next(
            (
                i
                for i, item in enumerate(placed)
                if isinstance(item, TextBlock)
                and item.bbox[1] >= table.top
                and item.bbox[0] < x1
                and item.bbox[2] > x0
            ),
            len(placed),
        )
        placed.insert(index, table)
    return tuple(placed)
