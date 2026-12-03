"""Read the grid beneath a caption enclosed within the first pair of rules."""

import re
from collections.abc import Sequence
from itertools import pairwise

from hearth.engine.pdf.open_tables import Cell, Grid, Row, line_cell, positioned_rows
from hearth.engine.pdf.structure import Line, clean_text

TABLE_LABEL = re.compile(r"Table\s+(?:[A-Z]?\d+(?:\.\d+)*|[IVXLCDM]+)\.?", re.I)


def _clusters(lines: Sequence[Line]) -> Row:
    """Contiguous horizontal ink within a single logical row, in page order."""
    groups: list[list[Line]] = []
    right = float("-inf")
    for line in sorted(lines, key=lambda line: line.bbox[0]):
        if line.bbox[0] >= right:
            groups.append([])
        groups[-1].append(line)
        right = max(right, line.bbox[2])
    return [
        Cell(
            min(line.bbox[0] for line in group),
            max(line.bbox[2] for line in group),
            clean_text(
                "\n".join(
                    line.text
                    for line in sorted(group, key=lambda line: (line.bbox[1], line.bbox[0]))
                )
            ),
        )
        for group in groups
    ]


def _bands(
    lines: Sequence[Line], size: float, header: Row, continuations: set[int]
) -> list[list[Line]]:
    """A broad band can contain several records separated only by vertical whitespace."""
    bands: list[list[Line]] = []
    bottom = float("-inf")
    for row in positioned_rows(lines, size):
        top = min(line.bbox[1] for line in row)
        # Adjacent complete baselines can be two records with no intervening rule.
        placed = _assign([line_cell(line) for line in row], header)
        starts_record = (
            placed and all(placed[1:]) and not any(id(line) in continuations for line in row)
        )
        if top - bottom > size * 0.65 or starts_record:
            bands.append([])
        bands[-1].extend(row)
        bottom = max(bottom, *(line.bbox[3] for line in row))
    return bands


def _assign(row: Row, header: Row) -> tuple[str, ...] | None:
    values = [""] * (len(header) + 1)
    for cell in row:
        owners = [i + 1 for i, name in enumerate(header) if cell.overlaps(name)]
        if cell.right <= header[0].left:
            owners = [0]
        if len(owners) != 1 or values[owners[0]]:
            return None
        values[owners[0]] = cell.text
    return tuple(values)


def caption_grid(
    lines: list[Line], rules: list[float], size: float, continuations: set[int]
) -> tuple[Grid, bool]:
    """The caller keeps the caption above the returned rows."""

    def ink(top: float, bottom: float) -> list[Line]:
        return [line for line in lines if top < (line.bbox[1] + line.bbox[3]) / 2 < bottom]

    header = _clusters(ink(rules[0], rules[1]))
    if not header:
        return (), False
    if len(rules) < 3:
        return (), False
    body = [
        _clusters(group)
        for top, bottom in pairwise(rules[1:])
        for group in _bands(ink(top, bottom), size, header, continuations)
    ]
    if not body:
        return (), False
    placed = [_assign(row, header) for row in body]
    if (
        len(header) >= 2
        and len(body) >= 2
        and all(placed)
        and all(any(row and row[i] for row in placed) for i in range(1, len(header) + 1))
    ):
        rows = [("", *(c.text for c in header)), *(r for r in placed if r)]
        if not any(row[0] for row in rows):
            rows = [r[1:] for r in rows]
        return tuple(rows), True
    return tuple(tuple(c.text for c in row) for row in [header, *body]), False
