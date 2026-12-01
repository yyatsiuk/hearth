"""Read a numeric table from its printed text even when rules divide groups of rows.

Start at a row of figures, then look immediately above it for the column labels. Every
assignment uses the ink's horizontal interval. An ambiguous group or shifted value keeps
the physical rows together without assigning values to headings.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

from hearth.engine.pdf_frame import Bbox
from hearth.engine.pdf_open_tables import Cell, Grid, Row, Rule, line_cell, positioned_rows
from hearth.engine.pdf_statement_rows import figures
from hearth.engine.pdf_structure import Line, TextBlock, clean_text, monospaced

_YEAR = re.compile(r"(?:19|20)\d{2}(?:\s*[-\u2013\u2014]|\s*\([^)]+\))?")
_UNIT = re.compile(r"\([^()]{1,12}\)")
_NUMBER = re.compile(
    r"(?:[\u2212\u2013\u2014-]|\(?[£$€+\u2013\u2212-]?\d[\d.,]*[%)]?|[\u2212\u2013-]\d[\d.,]*%)$"
)


@dataclass(frozen=True, slots=True)
class Measured:
    bbox: Bbox
    rows: Grid
    lines: tuple[Line, ...]
    unaligned_header_rows: int | None


def _cells(row: Sequence[Line], first_column: float | None = None) -> Row:
    cells: Row = []
    for line in row:
        cell = line_cell(line)
        # A line can contain adjacent values, or the stub and the first value. Split
        # only at measured word positions. A printed thousands group stays one value.
        if first_column is not None and cell.right <= first_column and line.figure_words:
            # A year inside a printed stub ("since FES 2023") belongs to the label.
            gap = line.figure_words[-1][0] - line.figure_words[-2][1]
            if gap <= max(span.size for span in line.spans) * 0.6:
                cells.append(cell)
                continue
        if line.figure_words and not _NUMBER.fullmatch(cell.text):
            nums = figures([line])
            if nums is not None and len(nums) > 1:
                cells.extend(n.core for n in nums if n.prefix is None and n.suffix is None)
                if any(n.prefix or n.suffix for n in nums):
                    return [line_cell(part) for part in row]
                continue
            last = line.figure_words[-1]
            if _NUMBER.fullmatch(last[2]) and re.search(r"[a-zA-Z]", cell.text[: -len(last[2])]):
                cells.append(
                    Cell(cell.left, line.figure_words[-2][1], cell.text[: -len(last[2])].strip())
                )
                cells.append(Cell(*last))
                continue
        cells.append(cell)
    return cells


def _numbers(cells: Row) -> Row:
    i = len(cells)
    while i and _NUMBER.fullmatch(cells[i - 1].text):
        i -= 1
    return cells[i:]


def _year_row(row: Sequence[Line]) -> bool:
    return len(row) >= 2 and all(_YEAR.fullmatch(line.text) for line in row)


def _above(rows: list[list[Line]], i: int, anchors: Row, size: float) -> tuple[int, int]:
    """Find the nearby header and any leading stub lines of the first record."""
    body = i
    while (
        body
        and rows[body - 1][-1].bbox[2] < anchors[0].left - size
        and (rows[body][0].bbox[1] - rows[body - 1][0].bbox[3] < size * 2)
    ):
        body -= 1
    start = body
    while start and body - start < 16:
        row = rows[start - 1]
        if rows[start][0].bbox[1] - row[0].bbox[3] > size * 2.5:
            break
        if any(len(line.text.split()) > 8 for line in row):
            break
        if len(row) == 1 and (
            row[0].bbox[0] < anchors[0].left - size * 4
            or sum(line_cell(row[0]).overlaps(c) for c in anchors) > 2
        ):
            break  # Caption, section heading or width-spanning prose.
        if not _year_row(row) and len(_numbers([line_cell(line) for line in row])) >= 2:
            break
        start -= 1
    return start, body


def _owners(cell: Cell, columns: Row) -> list[int]:
    return [i for i, col in enumerate(columns) if cell.overlaps(col)]


def _heading_owners(
    row: list[Line],
    parts: Row,
    columns: Row,
    labels: list[list[str]],
    size: float,
    rules: Sequence[Rule],
    following_years: list[Line],
) -> list[list[int]] | None:
    assignments = [_owners(c, columns) for c in parts]
    if len(parts) == 1 and following_years:
        # A horizontal rule between a printed parent and the dates below it
        # identifies its full span (the US budget's two extra Totals columns).
        top = (row[0].bbox[1] + row[0].bbox[3]) / 2
        bottom = (following_years[0].bbox[1] + following_years[0].bbox[3]) / 2
        bars = [
            (left, right)
            for left, right, y in rules
            if top < y < bottom and left <= parts[0].left < parts[0].right <= right
        ]
        if not bars:
            return None
        left, right = min(bars, key=lambda b: b[1] - b[0])
        assignments = [[i for i, col in enumerate(columns) if left <= col.center <= right]]
    elif _year_row(row) and 1 < len(parts) < len(columns) and all(len(a) <= 1 for a in assignments):
        # A centered year over several comparable subcolumns (BoE pension schemes).
        # Only expand a group when the complete row partitions the columns symmetrically.
        groups = [
            [
                i
                for i, col in enumerate(columns)
                if min(parts, key=lambda p: abs(p.center - col.center)) is part
            ]
            for part in parts
        ]
        if all(
            len(g) > 1 and abs(p.center - (columns[g[0]].center + columns[g[-1]].center) / 2) < size
            for p, g in zip(parts, groups, strict=True)
        ):
            if len({tuple(tuple(labels[i]) for i in group) for group in groups}) != 1:
                return None
            assignments = groups
    elif any(len(indices) > 1 for indices in assignments):
        # Ink across leaf columns does not establish the extent of a parent heading.
        return None
    return assignments


def _labels(rows: list[list[Line]], anchors: Row, size: float, rules: Sequence[Rule]) -> Row | None:
    columns = anchors.copy()
    labels: list[list[str]] = [[] for _ in columns]
    for row in reversed(rows):
        parts = [line_cell(line) for line in row]
        following = rows[1] if row is rows[0] and len(rows) > 1 and _year_row(rows[1]) else []
        assignments = _heading_owners(row, parts, columns, labels, size, rules, following)
        if assignments is None:
            return None
        assigned: set[int] = set()
        for part, owners in zip(parts, assignments, strict=True):
            if not owners or assigned.intersection(owners):
                return None
            if (
                len(owners) > 1
                and abs(part.center - (columns[owners[0]].center + columns[owners[-1]].center) / 2)
                > size
            ):
                return None
            assigned.update(owners)
            for i in owners:
                labels[i].insert(0, part.text)
                if len(owners) == 1:
                    col = columns[i]
                    columns[i] = Cell(min(col.left, part.left), max(col.right, part.right), "")
    if not all(labels) or any(a.overlaps(b) for a, b in pairwise(columns)):
        return None
    return [
        Cell(
            c.left,
            c.right,
            clean_text(re.sub(r"(?<=\d)([-\u2013\u2014])\n", r"\1", "\n".join(words))),
        )
        for c, words in zip(columns, labels, strict=True)
    ]


def _values(cells: Row, columns: Row) -> tuple[str, ...] | None:
    values = [""] * (len(columns) + 1)
    for cell in cells:
        if cell.right <= columns[0].left:
            if values[0]:
                return None  # A detached figure cannot silently become part of the stub.
            values[0] = cell.text
            continue
        owners = _owners(cell, columns)
        if len(owners) != 1 or values[owners[0] + 1]:
            return None
        values[owners[0] + 1] = cell.text
    return tuple(values)


def _body_rows(
    rows: list[list[Line]], first: int, anchors: Row, size: float
) -> list[tuple[list[Line], Row]]:
    body: list[tuple[list[Line], Row]] = []
    last_data = 0
    for j in range(first, len(rows)):
        row = rows[j]
        if (j > first and row[0].bbox[1] - rows[j - 1][0].bbox[3] > size * 3.5) or _year_row(row):
            break
        # A rotated running title can have its midpoint inside the table.
        row = [line for line in row if line.bbox[3] - line.bbox[1] < size * 4]
        if not row:
            continue
        cells = _cells(row, anchors[0].left)
        numbers = [c for c in _numbers(cells) if c.right >= anchors[0].left]
        # A measured record may mix an amount with a text marker such as N/A.
        fields = [cell for cell in cells if cell.right >= anchors[0].left]
        positioned = (
            len(cells) >= 2
            and fields
            and all(_owners(c, anchors) for c in fields)
            and (len(fields) == len(anchors) or any(_NUMBER.fullmatch(c.text) for c in fields))
        )
        if fields and not (numbers or positioned):
            break
        body.append((row, cells))
        if numbers or positioned:
            last_data = len(body)
    if 1 < last_data < len(body):
        before, amounts, after = body[last_data - 2 : last_data + 1]
        if (
            len(before[1]) == len(after[1]) == 1
            and not _numbers(before[1])
            and len(_numbers(amounts[1])) == len(amounts[1])
            and _centered_stub(before[0], amounts[0], after[0], size)
        ):
            last_data += 1
    return body[:last_data]


def _centered_stub(above: list[Line], amounts: list[Line], below: list[Line], size: float) -> bool:
    # Canadian budget: the amounts are vertically centred between two lines of the label.
    a, v, b = (row[0].bbox[1] + row[0].bbox[3] for row in (above, amounts, below))
    return (
        abs(above[0].bbox[0] - below[0].bbox[0]) < size
        and 0 < v - a < 2 * size
        and 0 < b - v < 2 * size
        and abs((v - a) - (b - v)) < size / 2
    )


def _wrapped_labels(
    complete: list[tuple[str, ...]],
    body: list[tuple[list[Line], Row]],
    blocks: dict[int, int],
    size: float,
) -> list[tuple[str, ...]]:
    # Wrap stub text only when its source block contains exactly one row with values.
    by_block: dict[int, list[int]] = {}
    for k, (row, _) in enumerate(body):
        by_block.setdefault(blocks[id(row[0])], []).append(k)
    skip = set()
    for indices in by_block.values():
        data = [k for k in indices if any(complete[k][1:])]
        if (
            len(data) == 1
            and len(indices) > 1
            and indices == list(range(indices[0], indices[-1] + 1))
        ):
            k = data[0]
            v = complete[k]
            complete[k] = (
                clean_text("\n".join(complete[j][0] for j in indices)),
                *v[1:],
            )
            skip.update(set(indices) - {k})
    for k in range(1, len(body) - 1):
        if (
            k in skip
            or k - 1 in skip
            or k + 1 in skip
            or complete[k][0]
            or not any(complete[k][1:])
        ):
            continue
        if (
            complete[k - 1][0]
            and complete[k + 1][0]
            and not any(complete[k - 1][1:])
            and not any(complete[k + 1][1:])
            and _centered_stub(body[k - 1][0], body[k][0], body[k + 1][0], size)
        ):
            complete[k] = (
                clean_text(complete[k - 1][0] + "\n" + complete[k + 1][0]),
                *complete[k][1:],
            )
            skip.update((k - 1, k + 1))
    return [v for k, v in enumerate(complete) if k not in skip]


def _candidate(
    rows: list[list[Line]],
    i: int,
    anchors: Row,
    size: float,
    blocks: dict[int, int],
    rules: Sequence[Rule],
) -> Measured | None:
    start, first = _above(rows, i, anchors, size)
    header = rows[start:first]
    if not header:
        return None
    dated = any(
        _year_row(row) or (len(row) >= 2 and all(_UNIT.fullmatch(line.text) for line in row))
        for row in header
    )
    # Wrapped field labels can start at different heights in adjacent columns (ONS).
    wrapped = (
        len(header) >= 2
        and sum(len(row) for row in header) >= len(anchors) * 2
        and any(len(row) >= 2 for row in header)
    )
    if not (dated or wrapped) or any(
        monospaced(s.font, s.flags) for row in header for line in row for s in line.spans
    ):
        return None
    columns = _labels(header, anchors, size, rules)
    if not dated and (
        columns is None or any(line.bbox[2] < anchors[0].left for row in header for line in row)
    ):
        return None  # Separate page columns can share the same baselines.
    body = _body_rows(rows, first, anchors, size)
    if sum(len(_numbers(cells)) == len(anchors) for _, cells in body) < 2:
        return None
    placed = [_values(cells, columns) for _, cells in body] if columns else []
    aligned = bool(placed) and all(placed)
    if aligned and columns:
        complete = [values for values in placed if values is not None]
        grid = [("", *(c.text for c in columns))]
        grid.extend(_wrapped_labels(complete, body, blocks, size))
    else:
        grid = [tuple(line.text for line in row) for row in header] + [
            tuple(c.text for c in cells) for _, cells in body
        ]
    lines = tuple(line for row in [*header, *(r for r, _ in body)] for line in row)
    box = (
        min(line.bbox[0] for line in lines),
        min(line.bbox[1] for line in lines),
        max(line.bbox[2] for line in lines),
        max(line.bbox[3] for line in lines),
    )
    return Measured(box, tuple(grid), lines, None if aligned else len(header))


def measured_tables(
    blocks: Sequence[TextBlock], size: float, rules: Sequence[Rule]
) -> Iterator[Measured]:
    lookup = {id(line): k for k, b in enumerate(blocks) for line in b.lines}
    rows = positioned_rows([line for b in blocks for line in b.lines], size)
    end = -1.0
    for i, row in enumerate(rows):
        if len(row) < 2 or row[0].bbox[1] <= end or _year_row(row):
            continue
        cells = _cells(row)
        anchors = _numbers(cells)
        if (
            2 <= len(anchors) <= 64
            and len(cells) - len(anchors) <= 1
            and not any(_YEAR.fullmatch(a.text) for a in anchors)
        ):
            if (
                len(anchors) == len(cells)
                and anchors[0].text.startswith(("£", "$", "€"))
                and anchors[1].left - anchors[0].right > size * 4
            ):
                anchors = anchors[1:]
            if (
                len(anchors) >= 2
                and (table := _candidate(rows, i, anchors, size, lookup, rules))
                and table.bbox[1] > end
            ):
                end = table.bbox[3]
                yield table
