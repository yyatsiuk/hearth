"""Recover cells from a header and recurring, non-overlapping bands of ink."""

import re
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby, pairwise

from hearth.engine.pdf.structure import Line, monospaced

Grid = tuple[tuple[str, ...], ...]
Rule = tuple[float, float, float]  # left, right, y
# Ticks, equations, TOC leaders, list markers and citations can line up like short rows.
_MARKER = re.compile(r"^(?:[•●▪]|\[\d+\]|\d+[.)](?:\s|$))|\.{3,}")
_NUMBER = re.compile(r"^[<>≤≥±+\u2212$€£-]?\s*\.?\d")
_WORD = re.compile(r"[^\W\d_]{2}", re.UNICODE)


@dataclass(frozen=True, slots=True)
class Cell:
    left: float
    right: float
    text: str

    @property
    def center(self) -> float:
        return (self.left + self.right) / 2

    def overlaps(self, other: "Cell") -> bool:
        return self.left < other.right and other.left < self.right


Row = list[Cell]


def positioned_rows(lines: Sequence[Line], size: float) -> list[list[Line]]:
    # Font ascents vary within a row; the middle of the ink is steadier than its top.
    def middle(line: Line) -> float:
        return (line.bbox[1] + line.bbox[3]) / 2

    rows: list[list[Line]] = []
    for line in sorted((line for line in lines if line.text), key=middle):
        if not rows or middle(line) - middle(rows[-1][0]) > size * 0.35:
            rows.append([])
        rows[-1].append(line)
    return [sorted(row, key=lambda line: line.bbox[0]) for row in rows]


def divided_header(
    lines: Sequence[Line],
    edges: tuple[float, ...],
    divider: float,
    size: float,
    *,
    bounds: tuple[float, float] | None = None,
) -> bool:
    """Does a ruled cell enclose several header fields and corresponding values?

    `bounds` are the table's outer borders. Without them every wide gap counts.
    """
    borders = (bounds[0], *edges, bounds[1]) if bounds else ()

    def spread(cell: int, pieces: list[Line]) -> bool:
        # Justified text is one line printed in pieces, from the cell's left border to its
        # right border: its gaps are word spaces. Fields leave room beside the border.
        pad = size * 0.5
        return bool(borders) and (
            pieces[0].bbox[0] - borders[cell] <= pad
            and borders[cell + 1] - pieces[-1].bbox[2] <= pad
        )

    def pairs(row: list[Line]) -> list[tuple[float, float]]:
        # A conspicuous gap between two pieces on one baseline inside the same border.
        found: list[tuple[float, float]] = []
        for cell, group in groupby(row, key=lambda line: bisect_right(edges, line.bbox[0])):
            pieces = list(group)
            if not spread(cell, pieces):
                found.extend(
                    (a.bbox[2], b.bbox[0])
                    for a, b in pairwise(pieces)
                    if b.bbox[0] - a.bbox[2] >= size
                )
        return found

    headers = [line for line in lines if (line.bbox[1] + line.bbox[3]) / 2 < divider]
    gaps = [gap for row in positioned_rows(headers, size) for gap in pairs(row)]
    if not gaps:
        return False
    data = [line for line in lines if (line.bbox[1] + line.bbox[3]) / 2 >= divider]
    return any(
        min(b, right) - max(a, left) >= size
        for row in positioned_rows(data, size)
        for a, b in pairs(row)
        for left, right in gaps
    )


def line_cell(line: Line) -> Cell:
    return Cell(line.bbox[0], line.bbox[2], line.text)


@dataclass(frozen=True, slots=True)
class Header:
    columns: Row
    groups: Row  # Printed parent headings with a measured horizontal extent.


def _members(
    cell: Cell, row: Row, leaf: Row, bars: Sequence[Rule], size: float
) -> tuple[Cell, Row]:
    # A short underline supplies the group's extent even for a one-word parent heading.
    widths = [bar for bar in bars if bar[0] <= cell.left and bar[1] >= cell.right]
    if widths:
        left, right, _ = min(widths, key=lambda bar: (bar[2], bar[1] - bar[0]))
        region = Cell(left, right, cell.text)
        return region, [c for c in leaf if region.left <= c.center <= region.right]
    if len(row) < len(leaf) and len(row) > 1 and not bars:
        # Without underlines, each child must cluster under a centered parent or matching stub.
        children = [c for c in leaf if min(row, key=lambda p: abs(p.center - c.center)) == cell]
        if len(children) > 1:
            center = (children[0].center + children[-1].center) / 2
            if abs(center - cell.center) <= size * 0.75:
                return cell, children
            return cell, []
    return cell, [c for c in leaf if cell.overlaps(c)]


def _header(lines: list[list[Line]], rules: Sequence[Rule], size: float) -> Header | None:
    rows = [[line_cell(line) for line in row] for row in lines]
    # The line naming the most fields establishes the columns; a stub may sit between rows.
    leaf = max(rows, key=len)
    labels: dict[Cell, list[str]] = {c: [] for c in leaf}
    groups: Row = []
    for row, level in zip(rows, lines, strict=True):
        # The first underline below this heading defines its group in a stacked header.
        middle = min((line.bbox[1] + line.bbox[3]) / 2 for line in level)
        below = [bar for bar in rules if bar[2] > middle]
        assigned: set[Cell] = set()
        for cell in row:
            region, members = (
                (cell, [cell]) if row is leaf else _members(cell, row, leaf, below, size)
            )
            if not members:
                if any(cell.overlaps(c) for c in labels):
                    return None
                labels[cell] = [cell.text]
                continue
            if assigned.intersection(members):
                return None
            assigned.update(members)
            if len(members) > 1 and rules:
                groups.append(region)
            for child in members:
                labels[child].append(cell.text)
    columns = [
        Cell(c.left, c.right, " / ".join(labels[c])) for c in sorted(labels, key=lambda c: c.left)
    ]
    if len(columns) < 2 or any(a.overlaps(b) for a, b in pairwise(columns)):
        return None
    return Header(columns, groups)


def _bands(header: Header, rows: list[Row]) -> Row:
    # Only ink overlapping exactly one heading can widen that column's observed extent.
    columns = header.columns
    bands = columns.copy()
    for row in rows:
        for cell in row:
            if _shared(cell, header) is not None:
                continue
            owners = [i for i, col in enumerate(columns) if col.overlaps(cell)]
            if len(owners) == 1:
                i = owners[0]
                old = bands[i]
                bands[i] = Cell(min(cell.left, old.left), max(cell.right, old.right), old.text)
    return bands


def _shared(cell: Cell, header: Header) -> int | None:
    # A value centered on a measured group, between its children, belongs to the parent.
    for i, group in enumerate(header.groups):
        if (
            group.left <= cell.left
            and cell.right <= group.right
            and abs(group.center - cell.center) <= 2
            and not any(col.left <= cell.center <= col.right for col in header.columns)
        ):
            return len(header.columns) + i
    return None


def _placed(header: Header, rows: list[Row]) -> Grid:
    bands = _bands(header, rows)
    if any(a.overlaps(b) for a, b in pairwise(bands)):
        return ()
    result = []
    for row in rows:
        values = [""] * (len(bands) + len(header.groups))
        for cell in row:
            index = _shared(cell, header)
            if index is None:
                owners = [
                    i
                    for i, band in enumerate(bands)
                    if band.left <= cell.left and cell.right <= band.right
                ]
                if len(owners) != 1:
                    return ()
                index = owners[0]
            if values[index] and not (
                values[index].replace(".", "", 1).isdecimal() and cell.text.isalpha()
            ):
                # A detached unit may share a measured numeric cell; two records must never fuse.
                return ()
            values[index] = (values[index] + " " + cell.text).strip()
        for value, group in zip(values[len(bands) :], header.groups, strict=True):
            if value and any(
                v and c.overlaps(group) for c, v in zip(bands, values[: len(bands)], strict=True)
            ):
                return ()  # A span and a child cannot occupy the same row and columns.
        result.append(tuple(values))
    names = [c.text for c in (*bands, *header.groups)]
    # Markdown has no colspan. Give shared values their printed parent heading exactly once.
    keep = [i for i in range(len(names)) if i < len(bands) or any(row[i] for row in result)]
    return tuple(tuple(row[i] for i in keep) for row in (names, *result))


def _body_row(lines: Sequence[Line], header: Header) -> Row:
    cells: Row = []
    for line in lines:
        cell = line_cell(line)
        # Split only a run crossing two leaf headings, at actual measured spaces within it.
        if (
            line.numeric_fields
            and sum(c.overlaps(cell) for c in header.columns) > 1
            and _shared(cell, header) is None
        ):
            cells.extend(Cell(*part) for part in line.numeric_fields)
        else:
            cells.append(cell)
    return cells


def _credible(grid: Grid, *, framed: bool, captioned: bool, column_major: bool) -> bool:
    if len(grid) < 3:
        return False
    head, *body = grid
    # Leaders, numbered items and aligned assignments are TOCs, lists or equations.
    if any(_MARKER.search(row[0]) or row[0].endswith("=") for row in grid):
        return False
    if (
        not any(_WORD.search(c) for c in head)
        or any(len(v.split()) > 12 for r in grid for v in r)
        or any(sum(bool(value) for value in row) < 2 for row in body)
    ):
        return False  # A lone fragment could be a continuation of the preceding row.
    # A caption identifies a table but does not turn the first line of numbers into labels.
    # A neighboring prose column can share all the same baselines.
    foreign_column = column_major and any(
        row[i] and not _NUMBER.match(row[i]) for row in body for i in range(1, len(head))
    )
    if foreign_column or (not framed and any(_NUMBER.match(c) for c in head[1:])):
        return False
    if captioned:
        return True
    # Without a caption, require measured values. Two columns of wrapped prose can align
    # on every baseline, even inside horizontal rules. A bare contents list has one page field.
    numeric = {i for row in body for i, value in enumerate(row[1:], 1) if _NUMBER.match(value)}
    # With no header divider, the first data row itself is never evidence of column names.
    enough = (
        bool(numeric)
        if framed
        else (len(numeric) >= 2 and all(any(ch.isalpha() for ch in name) for name in head))
    )
    return enough and all(any(_NUMBER.match(value) for value in row[1:]) for row in body)


def open_grid(
    lines: Sequence[Line],
    size: float,
    *,
    divider: float | None = None,
    rules: Sequence[Rule] = (),
    captioned: bool = False,
    column_major: bool = False,
) -> Grid:
    # Fixed-width material is kept as code. A table needs a header and repeated body baselines.
    if any(monospaced(s.font, s.flags) for line in lines for s in line.spans if s.text.strip()):
        return ()
    rows = positioned_rows(lines, size)
    if len(rows) < 3:
        return ()
    depth = 1
    if divider is not None:
        depth = sum(
            all((line.bbox[1] + line.bbox[3]) / 2 < divider for line in row) for row in rows
        )
    elif len(rows[0]) < len(rows[1]) and all(not _NUMBER.match(line.text) for line in rows[1]):
        # An unruled group heading has fewer fields than the line of labels below it.
        depth = 2
    if not 1 <= depth <= 3 or len(rows) - depth < 2:
        return ()
    # Bound the rectangular output and alignment work on dense plot/character matrices.
    if max(map(len, rows[:depth])) > 64 or len(rows) * max(map(len, rows[:depth])) > 4096:
        return ()
    header = _header(rows[:depth], rules, size)
    if header is None:
        return ()
    body = [_body_row(row, header) for row in rows[depth:]]
    grid = _placed(header, body)
    return (
        grid
        if _credible(
            grid, framed=divider is not None, captioned=captioned, column_major=column_major
        )
        else ()
    )
