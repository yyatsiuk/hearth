"""Tables whose rows are separated by drawn rules, read cell by cell from positioned text.

A generic table finder (PyMuPDF's find_tables, measured before the move to PDFium) finds no
table in RFC 9110 (its cells paint only their own border pieces, without inner vertical
lines) and its text strategy splits words mid-cell, so this module reads the rule grid
itself. When edges are missing, positioned text must independently establish the columns.
"""

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise

from hearth.engine.pdf.caption_grid import TABLE_LABEL, caption_grid
from hearth.engine.pdf.category_tables import category_tables
from hearth.engine.pdf.frame import Bbox
from hearth.engine.pdf.measured_rows import measured_tables
from hearth.engine.pdf.open_tables import divided_header, open_grid, positioned_rows
from hearth.engine.pdf.shapes import Shape
from hearth.engine.pdf.spanned_tables import spanned_table
from hearth.engine.pdf.statements import statements
from hearth.engine.pdf.structure import Line, TextBlock, clean_text
from hearth.engine.pdf.table_regions import caption_kind, captions, text_regions
from hearth.engine.pdf.table_text import PdfTable

_THIN = 3.0  # A filled rectangle at most this thick is a drawn rule.
_SNAP = 2.0  # Rule ends and breaks within this distance are the same position.
# Lines closer than this are one border drawn double: no column is narrower than a letter.
# A regulation drew its cell borders 3-5 pt apart; each line was an edge, and the empty
# sliver between them failed the table on 3 of its 357 pages (2026-12-20).
_DOUBLED = 6.0
_MIN_RULE = 12.0  # Shorter strokes are glyph decoration, not table rules.
_MAX_ROW_BODIES = 12  # A row taller than this many body sizes is a framed passage, not a row.
# Word processors paint each cell's borders alone, so a column's vertical rule is a chain of
# pieces that stop a few points short of the rules between rows (measured: 5.3 pt on a 14 pt
# table, 2026-12-19). Pieces this close are one drawn line.
_PIECE_GAP = 8.0

_AMOUNT = re.compile(r"[$£€(+-]?[\d,]+(?:\.\d+)?%?\)?|[\u2013\u2014-]")
_WORD = re.compile(r"[^\W\d_]{2,}")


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


def _drawn_span(
    sides: Sequence[_Vertical], x: float, top: float, bottom: float
) -> tuple[float, float] | None:
    """The drawn vertical line at x that reaches from top to bottom, with its whole extent."""
    pieces = sorted((v.y0, v.y1) for v in sides if abs(v.x - x) <= _SNAP)
    lines: list[tuple[float, float]] = []
    for y0, y1 in pieces:
        if lines and y0 - lines[-1][1] <= _PIECE_GAP:
            lines[-1] = (lines[-1][0], max(lines[-1][1], y1))
        else:
            lines.append((y0, y1))
    return next(
        ((a, b) for a, b in lines if a <= top + _PIECE_GAP and b >= bottom - _PIECE_GAP), None
    )


def _continues(last: _Rule, rule: _Rule, body: float, sides: list[_Vertical]) -> bool:
    gap = rule.y - last.y
    same_extent = max(abs(last.x0 - rule.x0), abs(last.x1 - rule.x1)) <= _SNAP
    if not same_extent or gap <= _SNAP:
        return False
    if gap <= body * _MAX_ROW_BODIES:
        return True
    # A tall cell can contain a list. Both sides must connect its rules for their full height,
    # by one line or by the pieces each row paints, and run on past one of them: a box that
    # ends exactly at its rules is a framed passage.
    for x in (rule.x0, rule.x1):
        span = _drawn_span(sides, x, last.y, rule.y)
        if span is None or not (span[0] < last.y - _SNAP or span[1] > rule.y + _SNAP):
            return False
    return True


def _stacks(rules: list[_Rule], body: float, sides: list[_Vertical]) -> list[list[_Rule]]:
    """Rules of equal extent stacked within one row height of each other."""
    stacks: list[list[_Rule]] = []
    for rule in rules:
        home = next((stack for stack in stacks if _continues(stack[-1], rule, body, sides)), None)
        if home is None:
            stacks.append([rule])
        else:
            home.append(rule)
    return [stack for stack in stacks if len(stack) >= 3]


def _frames(rules: list[_Rule], verticals: list[_Vertical], size: float) -> Iterable[list[_Rule]]:
    for stack in _stacks(rules, size, verticals):
        sides = [v for v in verticals if abs(v.x - stack[0].x0) <= _SNAP]
        start = 0
        for i, (top, bottom) in enumerate(pairwise(stack)):
            if bottom.y - top.y <= size * 3:
                continue
            # A closed box above and another below can share the same width
            # (Cambridge instruction diagrams). Text between them belongs to neither.
            if (
                any(abs(v.y1 - top.y) <= _SNAP for v in sides)
                and any(abs(v.y0 - bottom.y) <= _SNAP for v in sides)
                and not any(v.y0 < (top.y + bottom.y) / 2 < v.y1 for v in sides)
            ):
                if i + 1 - start >= 3:
                    yield stack[start : i + 1]
                start = i + 1
        if len(stack) - start >= 3:
            yield stack[start:]


def _columns(stack: list[_Rule], verticals: list[_Vertical]) -> tuple[float, ...]:
    x0, x1 = stack[0].x0, stack[0].x1
    shortest = min(b.y - a.y for a, b in pairwise(stack))
    votes = [x for rule in stack for x in rule.breaks]
    # A vertical rule crossing at least one whole row is a column edge (fully ruled grids); a
    # cell's own piece stops a few points short of the rules around it.
    votes += [
        v.x
        for v in verticals
        if x0 + _SNAP < v.x < x1 - _SNAP
        and v.y0 <= stack[-1].y + _SNAP
        and v.y1 >= stack[0].y - _SNAP
        and v.y1 - v.y0 >= max(_MIN_RULE, shortest - _PIECE_GAP)
    ] * 2
    clusters: list[list[float]] = []
    for x in sorted(votes):
        if clusters and x - clusters[-1][-1] <= _SNAP:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    # One stray piece end is noise; an edge must recur across rules or be a drawn line.
    edges = [sum(c) / len(c) for c in clusters if len(c) >= 2]
    return _single_borders(edges, x0, x1)


def _single_borders(edges: list[float], x0: float, x1: float) -> tuple[float, ...]:
    """The edges with each double-drawn border counted once (`_DOUBLED`)."""
    kept: list[float] = []
    for x in edges:
        if x - x0 < _DOUBLED or x1 - x < _DOUBLED:
            continue  # The inner line of a doubled outer border.
        if kept and x - kept[-1] < _DOUBLED:
            kept[-1] = (kept[-1] + x) / 2
        else:
            kept.append(x)
    return tuple(kept)


def _parts(line: Line, edges: tuple[float, ...]) -> Iterable[tuple[float, float, str]]:
    # Adjacent bit numbers or amounts can share a span across a rule. PDFium's
    # word positions can separate them without estimating character widths.
    if (
        line.figure_words
        and any(
            span.bbox[0] + _SNAP < x < span.bbox[2] - _SNAP for x in edges for span in line.spans
        )
        and not any(
            left + _SNAP < x < right - _SNAP for left, right, _ in line.figure_words for x in edges
        )
    ):
        yield from ((left, right, word + " ") for left, right, word in line.figure_words)
    else:
        yield from ((s.bbox[0], s.bbox[2], s.text) for s in line.spans)


# A piece of a cell: its text, and whether it ends its printed line (nothing of the line
# was printed to its right, not even a hyphen pushed past the column's rule).
_Piece = tuple[str, bool]


def _cuts_words(grid: list[list[list[_Piece]]]) -> bool:
    """Whether the table's wrapped lines keep the space at a break between words.

    A word processor leaves that space in the text, so a wrapped line that ends on a bare
    letter was cut inside a word. A PDF that drops every line-end space shows no such lines,
    and a bare letter there says nothing.
    """
    ends = [
        text
        for row in grid
        for cell in row
        for text, last in cell[:-1]
        if last and text.rstrip()[-1:].isalpha()
    ]
    spaced = sum(text[-1:].isspace() for text in ends)
    # Most breaks must carry the space: 12,681 of 12,706 in a 357-page regulation did.
    return spaced >= 3 and spaced >= 4 * (len(ends) - spaced)


def _cell_text(cell: list[_Piece], cuts_words: bool) -> str:
    text = ""
    for index, (piece, _) in enumerate(cell):
        before = cell[index - 1] if index else None
        # The halves of a word cut at the cell edge: a bare letter, then a lowercase one.
        cut = (
            cuts_words
            and before is not None
            and before[1]
            and before[0][-1:].isalpha()
            and piece[:1].islower()
        )
        text += piece if before is None or cut else "\n" + piece
    return clean_text(re.sub(r"(?<=[a-z]/)\s*\n(?=[a-z])", "", text))


def _cells(
    lines: list[Line], stack: list[_Rule], edges: tuple[float, ...], size: float
) -> tuple[tuple[str, ...], ...]:
    grid: list[list[list[_Piece]]] = [
        [[] for _ in range(len(edges) + 1)] for _ in range(len(stack) - 1)
    ]
    # Pieces of one printed line (justified text) differ in top by a letter's height: read
    # them by printed row, left to right, not by top.
    for line in (line for row in positioned_rows(lines, size) for line in row):
        middle = (line.bbox[1] + line.bbox[3]) / 2
        row = next(i for i in range(len(stack) - 1) if middle < stack[i + 1].y)
        parts: dict[int, str] = {}
        for left, _, text in _parts(line, edges):
            column = sum(left + 1 > edge for edge in edges)
            parts[column] = parts.get(column, "") + text
        for column, text in parts.items():
            grid[row][column].append((text, column == max(parts)))
    cuts = _cuts_words(grid)
    return tuple(
        tuple(_cell_text(cell, cuts) for cell in row)
        for row in grid
        if any(text.strip() for cell in row for text, _ in cell)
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


def _labelled_amounts(row: list[Line], edges: tuple[float, ...]) -> bool:
    return (
        len(row) >= 3
        and row[0].bbox[2] <= edges[0] + _SNAP
        and bool(_WORD.search(row[0].text) or row[0].text.startswith(("£", "$", "€")))
        and len(
            {
                sum(line.bbox[0] > edge for edge in edges)
                for line in row[1:]
                if line.bbox[0] >= edges[0] - _SNAP and _AMOUNT.fullmatch(line.text)
            }
        )
        >= 2
    )


def _ambiguous_frame(
    lines: list[Line], stack: list[_Rule], edges: tuple[float, ...], size: float
) -> bool:
    """Reject group borders that fuse fields, or a data record promoted to the header."""
    if divided_header(lines, edges, stack[1].y, size, bounds=(stack[0].x0, stack[0].x1)):
        return True
    previous = -1
    for row in positioned_rows(lines, size):
        mid = (row[0].bbox[1] + row[0].bbox[3]) / 2
        band = next((i for i, rule in enumerate(stack[1:]) if mid < rule.y), len(stack) - 1)
        # Repeated labelled records between the same rules (Canadian budget).
        if (
            len(row) >= 2
            and row[0].bbox[0] < edges[0]
            and _WORD.search(row[0].text)
            and sum(_AMOUNT.fullmatch(line.text) is not None for line in row[1:])
            >= min(2, len(edges))
        ):
            if previous == band:
                return True
            previous = band
        # A line may already have one span per cell (AES matrices). Check the ink
        # _cells actually assigns, not the rectangle surrounding the entire line.
        if any(
            left + _SNAP < edge < right - _SNAP
            for line in row
            for left, right, text in _parts(line, edges)
            if text.strip()
            for edge in edges
        ):
            return True
    return False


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
        elif caption == "table":
            physical = positioned_rows(lines, body)
            if (
                len(physical) >= 3
                and all(len(row) >= 2 for row in physical)
                and any(
                    len(row) == len(physical[0]) and any(line.text[:1].isdigit() for line in row)
                    for row in physical[1:]
                )
            ):
                claimed.append(box)
                yield PdfTable(box, tuple(tuple(line.text for line in row) for row in physical), 1)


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


def _captioned_frame(
    stack: list[_Rule], rules: list[_Rule], blocks: tuple[TextBlock, ...], body: float
) -> PdfTable | None:
    first, second, *_ = stack
    caption_box = (first.x0, first.y, first.x1, second.y)
    if not any(
        TABLE_LABEL.fullmatch(line.text)
        for block in blocks
        if _overlaps(caption_box, block.bbox)
        for line in block.lines
        if _inside(line, caption_box)
    ):
        return None
    bounds = [r.y for r in stack[1:]]
    # Some reports draw only the caption, header and bottom edge. The first matching
    # rule below the header bounds the body even across a tall multi-line record.
    if len(bounds) == 2:
        end = next(
            (
                r
                for r in rules
                if r.y > bounds[-1]
                and abs(r.x0 - first.x0) <= _SNAP
                and abs(r.x1 - first.x1) <= _SNAP
            ),
            None,
        )
        if end:
            bounds.append(end.y)
    box = (first.x0, bounds[0], first.x1, bounds[-1])
    lines = [
        line
        for block in blocks
        if _overlaps(box, block.bbox)
        for line in block.lines
        if _inside(line, box)
    ]
    # A tall captioned record can wrap inside each column (BIS Main use case).
    continuations = {
        id(b)
        for block in blocks
        if _overlaps(box, block.bbox)
        for a, b in pairwise(block.lines)
        if a.bbox[0] < b.bbox[2] and b.bbox[0] < a.bbox[2] and a.bbox[1] < b.bbox[1]
    }
    if len(stack) == 3:
        physical = positioned_rows(lines, body)
        if any(
            b[0].bbox[1] - max(line.bbox[3] for line in a) > 4 * body for a, b in pairwise(physical)
        ) or any(TABLE_LABEL.fullmatch(line.text) for line in lines):
            return None  # A later table can have the same width.
    rows, aligned = caption_grid(lines, bounds, body, continuations)
    return PdfTable(box, rows, None if aligned else 1) if rows else None


def _cuts_records(blocks: tuple[TextBlock, ...], box: Bbox, size: float) -> bool:
    # In instruction diagrams each boxed bit field continues with its mnemonic
    # just outside the border, on the same baseline in the same PDF text block.
    crossings = [
        right
        for block in blocks
        if block.bbox[0] < box[2] < block.bbox[2] and _overlaps(box, block.bbox)
        for left, right in pairwise(block.lines)
        if _inside(left, box)
        and box[2] <= right.bbox[0] <= box[2] + size
        and abs(left.bbox[1] - right.bbox[1]) < size * 0.5
    ]
    return len(positioned_rows(crossings, size)) >= 2


def _external_header(row: list[Line], edges: tuple[float, ...]) -> bool:
    # A header outside the frame must still label every value column in order.
    columns = [sum(line.bbox[0] + 1 > x for x in edges) for line in row]
    return (
        columns in (list(range(len(edges) + 1)), list(range(1, len(edges) + 1)))
        and all(
            not (line.bbox[0] + _SNAP < x < line.bbox[2] - _SNAP) for x in edges for line in row
        )
        and all(
            _WORD.search(line.text) or re.fullmatch(r"(?:19|20)\d{2}", line.text) for line in row
        )
    )


def _row_style(lines: list[Line], top: float, bottom: float) -> tuple[str, float] | None:
    styles: Counter[tuple[str, float]] = Counter()
    for line in lines:
        if top < (line.bbox[1] + line.bbox[3]) / 2 < bottom:
            for span in line.spans:
                styles[(span.font, round(span.size, 1))] += len(span.text.strip())
    return styles.most_common(1)[0][0] if styles else None


def _ruled_table(
    box: Bbox,
    lines: list[Line],
    blocks: tuple[TextBlock, ...],
    stack: list[_Rule],
    edges: tuple[float, ...],
    caption: str,
    size: float,
) -> PdfTable | None:
    rows = _cells(lines, stack, edges, size)
    if not _plausible(rows) or _cuts_records(blocks, box, size):
        return None
    above = (box[0], box[1] - 2 * size, box[2], box[1])
    above_lines = [
        line
        for block in blocks
        if _overlaps(block.bbox, above)
        for line in block.lines
        if _inside(line, above)
    ]
    physical = positioned_rows(lines, size)
    divider = next(
        (
            i
            for i, row in enumerate(physical)
            if (row[0].bbox[1] + row[0].bbox[3]) / 2 >= stack[1].y
        ),
        len(physical),
    )
    # BoE draws rules between amounts, sometimes after the first record. A labelled
    # record distinguishes this from a row of bit positions above a technical diagram.
    preceding = positioned_rows(above_lines, size)
    leading = any(_labelled_amounts(row, edges) for row in preceding)
    first_data = next(
        (i for i, row in enumerate(physical[:divider]) if _labelled_amounts(row, edges)), divider
    )
    if first_data == 0 and preceding and _external_header(preceding[-1], edges):
        outside = preceding[-1]
        top = min(line.bbox[1] for line in outside)
        box = (box[0], top, box[2], box[3])
        stack = [_Rule(box[0], box[2], top), *stack]
        lines = [*outside, *lines]
        rows = _cells(lines, stack, edges, size)
        physical = [outside, *physical]
        divider = first_data = 1
        leading = False
    # A page can start with complete data records and no header. Keep its measured
    # columns as a candidate; only the previous page can supply their names.
    headerless = (
        first_data == 0
        and len(physical) == len(rows)
        and all(_labelled_amounts(row, edges) for row in physical)
    )
    if not leading and (first_data == divider or headerless):
        if not _ambiguous_frame(lines, stack, edges, size):
            return PdfTable(
                box,
                rows,
                unaligned_header_rows=0 if headerless else None,
                column_edges=(box[0], *edges, box[2]),
                first_style=_row_style(lines, stack[0].y, stack[1].y),
                body_style=_row_style(lines, stack[1].y, stack[-1].y),
            )
        aligned = open_grid(lines, size, divider=stack[1].y, captioned=caption == "table")
        if aligned:
            return PdfTable(box, aligned)
    if not 0 < divider < len(physical):
        return None
    if leading:
        physical = [*preceding, *physical]
        box = (box[0], min(line.bbox[1] for row in preceding for line in row), box[2], box[3])
        first_data = next(i for i, row in enumerate(preceding) if _labelled_amounts(row, edges))
    return PdfTable(box, tuple(tuple(line.text for line in row) for row in physical), first_data)


def _intersects(a: Bbox, b: Bbox) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _opens_page(blocks: tuple[TextBlock, ...], box: Bbox) -> bool:
    """Whether nothing but a running head or a page number stands above the box."""
    above = (line for block in blocks for line in block.lines if line.bbox[3] <= box[1] + 1)
    return sum(bool(line.text.strip()) for line in above) <= 1


def _boxed_rows(
    rules: list[_Rule],
    verticals: list[_Vertical],
    blocks: tuple[TextBlock, ...],
    labels: Sequence[tuple[Bbox, str]],
    taken: Sequence[Bbox],
    size: float,
) -> Iterable[PdfTable]:
    """Rows drawn alone: two adjacent rules with at least three cells drawn between them.

    A table that continues on the next page often resumes with a part of its last row, boxed
    by its own two rules and with no header. Only the table above, on the previous page, can
    name its columns, so each row is a candidate for `join_continuations`, and says its
    columns are not aligned until one joins it. Rows are never left as running text.
    """
    for top, bottom in pairwise(sorted(rules, key=lambda r: (r.y, r.x0))):
        box = (top.x0, top.y, top.x1, bottom.y)
        if (
            max(abs(top.x0 - bottom.x0), abs(top.x1 - bottom.x1)) > _SNAP
            or bottom.y - top.y <= size
            or any(_intersects(box, other) for other in taken)
            or caption_kind(box, labels, size).startswith("fig")
        ):
            continue
        edges = _columns([top, bottom], verticals)
        if len(edges) < 2 or not all(_drawn_span(verticals, x, box[1], box[3]) for x in edges):
            continue
        lines = [line for block in blocks for line in block.lines if _inside(line, box)]
        rows = _cells(lines, [top, bottom], edges, size)
        filled = sum(map(bool, rows[0])) if len(rows) == 1 else 0
        # The rest of a row that began on the previous page may hold text in one cell only.
        if (filled >= 2 or (filled == 1 and _opens_page(blocks, box))) and any(
            map(_WORD.search, rows[0])
        ):
            style = _row_style(lines, box[1], box[3])
            edge_set = (box[0], *edges, box[2])
            yield PdfTable(box, rows, 0, edge_set, style, style)


def _section_band(
    stack: list[_Rule],
    index: int,
    edges: tuple[float, ...],
    verticals: list[_Vertical],
    lines: list[Line],
    size: float,
) -> bool:
    """A full-width row inside a frame: no column line drawn through it, its text across one.

    A regulation's tables put a title such as the criteria for a second review between two
    blocks of rows (2026-12-20). Read as a row, its title crossed the column edges and the
    whole frame was rejected; a row that merges only some columns keeps a line at the others.
    """
    top, bottom = stack[index].y, stack[index + 1].y
    if any(_drawn_span(verticals, x, top, bottom) for x in edges):
        return False
    inside = [line for line in lines if top < (line.bbox[1] + line.bbox[3]) / 2 < bottom]
    return any(
        left + _SNAP < edge < right - _SNAP
        for line in inside
        for left, right, text in _parts(line, edges)
        if text.strip()
        for edge in edges
    )


def _sections(
    stack: list[_Rule], verticals: list[_Vertical], blocks: tuple[TextBlock, ...], size: float
) -> list[list[_Rule]]:
    """The frame split at its full-width rows; a part needs a header and a row to stay."""
    edges = _columns(stack, verticals)
    box = (stack[0].x0, stack[0].y, stack[0].x1, stack[-1].y)
    lines = [line for block in blocks for line in block.lines if _inside(line, box)]
    cuts = [
        i
        for i in range(len(stack) - 1)
        if edges and _section_band(stack, i, edges, verticals, lines, size)
    ]
    if not cuts:
        return [stack]
    starts = [0, *(i + 1 for i in cuts)]
    ends = [*(i + 1 for i in cuts), len(stack)]
    return [stack[a:b] for a, b in zip(starts, ends, strict=True) if b - a >= 3]


def _drawn_tables(
    drawings: Sequence[Shape],
    blocks: tuple[TextBlock, ...],
    body: float,
    financial_boxes: list[Bbox],
) -> tuple[list[PdfTable], list[PdfTable], list[_Rule]]:
    flat, verticals = _segments(drawings)
    labels = captions(blocks)
    rules = _rules(flat)
    tables = [
        t
        for t in category_tables(drawings, blocks)
        if not any(_overlaps(t.bbox, rect) for rect in financial_boxes)
    ]
    occupied = [s.bbox for s in drawings if s.bbox[3] - s.bbox[1] > _THIN]
    occupied.extend(financial_boxes)
    uncertain: list[PdfTable] = []
    frames = list(_frames(rules, verticals, body))
    for stack in (part for frame in frames for part in _sections(frame, verticals, blocks, body)):
        edges = _columns(stack, verticals)
        box = (stack[0].x0, stack[0].y, stack[0].x1, stack[-1].y)
        if any(_overlaps(box, rect) for rect in financial_boxes) or any(
            _overlaps(box, t.bbox) for t in tables
        ):
            continue
        captioned = _captioned_frame(stack, rules, blocks, body)
        if captioned:
            tables.append(captioned)
            occupied.append(captioned.bbox)
            continue
        lines = [line for block in blocks for line in block.lines if _inside(line, box)]
        if not edges:
            # When text columns start immediately above the first rule, it separates rows
            # rather than bounding the table. Let the text region include that leading row.
            above = (box[0], box[1] - body, box[2], box[1])
            if sum(_inside(line, above) for block in blocks for line in block.lines) >= 2:
                continue
        occupied.append(box)
        caption = caption_kind(box, labels, body)
        if edges:
            table = spanned_table(box, stack, edges, rules, verticals, lines, body)
            if table is None:
                table = _ruled_table(box, lines, blocks, stack, edges, caption, body)
            if table:
                (uncertain if table.unaligned_header_rows is not None else tables).append(table)
        else:
            rows = _horizontal_grid(lines, box, drawings, rules, stack[1].y, caption, body)
            if _plausible(rows):
                tables.append(PdfTable(box, rows))
    taken = [(f[0].x0, f[0].y, f[0].x1, f[-1].y) for f in frames]
    taken.extend(t.bbox for t in (*tables, *uncertain))
    taken.extend(financial_boxes)
    uncertain.extend(_boxed_rows(rules, verticals, blocks, labels, taken, body))
    for table in _unruled(blocks, occupied, rules, labels, body):
        if table.unaligned_header_rows is not None:
            uncertain.append(table)
        else:
            tables.append(table)
    return tables, uncertain, rules


def page_tables(
    drawings: Sequence[Shape], blocks: tuple[TextBlock, ...], body: float
) -> tuple[tuple[PdfTable, ...], tuple[TextBlock, ...]]:
    """Tables found on the page, and the page's text blocks with the table text removed."""
    labels = captions(blocks)
    financial = tuple(
        statement
        for statement in statements(blocks, body)
        if not caption_kind(statement.bbox, labels, body).startswith("fig")
    )
    financial_boxes = [statement.bbox for statement in financial]
    tables, uncertain, rules = _drawn_tables(drawings, blocks, body, financial_boxes)
    boxes = [table.bbox for table in tables]
    measured = [
        m
        for m in measured_tables(blocks, body, [(r.x0, r.x1, r.y) for r in rules])
        if not any(_overlaps(m.bbox, rect) for rect in financial_boxes + boxes)
        and not caption_kind(m.bbox, labels, body).startswith("fig")
    ]
    measured_boxes = [m.bbox for m in measured]
    for pending in uncertain:
        if not any(_overlaps(pending.bbox, rect) for rect in measured_boxes + boxes):
            tables.append(pending)
            boxes.append(pending.bbox)
    tables.extend(PdfTable(m.bbox, m.rows, m.unaligned_header_rows) for m in measured)
    claimed = {id(line) for statement in financial for line in statement.lines}
    claimed.update(id(line) for m in measured for line in m.lines)
    kept = tuple(part for block in blocks if (part := _without(block, boxes, claimed)) is not None)
    # Captions and units can share the date baseline. Order the table at its first body row.
    tables.extend(
        PdfTable((s.bbox[0], s.body_top, s.bbox[2], s.bbox[3]), s.rows) for s in financial
    )
    return tuple(tables), kept
