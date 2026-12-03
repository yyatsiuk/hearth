"""Recover rows of shaded cells beneath recurring category headings."""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from itertools import groupby, pairwise

from hearth.engine.pdf.frame import Bbox
from hearth.engine.pdf.shapes import Shape
from hearth.engine.pdf.structure import Line, TextBlock, clean_text
from hearth.engine.pdf.table_text import PdfTable

_TOL = 1.0


def _bands(drawings: Sequence[Shape]) -> Iterator[list[list[Bbox]]]:
    rects = {
        (round(rect[0], 1), round(rect[1], 1), round(rect[2], 1), round(rect[3], 1))
        for shape in drawings
        if not shape.stroked
        for rect in shape.rects
        if rect[3] - rect[1] > 3 and rect[2] - rect[0] > 12
    }
    if len(rects) < 6:
        return
    by_width: dict[tuple[float, float], list[list[Bbox]]] = defaultdict(list)
    for _, entries in groupby(
        sorted(rects, key=lambda b: (b[1], b[3], b[0])), key=lambda b: (b[1], b[3])
    ):
        cells = list(entries)
        if 1 <= len(cells) <= 8 and all(abs(a[2] - b[0]) < _TOL for a, b in pairwise(cells)):
            by_width[cells[0][0], cells[-1][2]].append(cells)
    for bands in by_width.values():
        start = 0
        for i in range(1, len(bands) + 1):
            if i == len(bands) or abs(bands[i - 1][0][3] - bands[i][0][1]) > _TOL:
                if i - start >= 5:
                    yield bands[start:i]
                start = i


def _row(ink: list[Line], cells: list[Bbox]) -> tuple[list[str], bool] | None:
    entries: list[list[str]] = [[] for _ in cells]
    for line in sorted(ink, key=lambda line: (line.bbox[1], line.bbox[0])):
        owner = next(
            (
                i
                for i, b in enumerate(cells)
                if b[0] - _TOL <= line.bbox[0] and line.bbox[2] <= b[2] + _TOL
            ),
            None,
        )
        if owner is None:
            return None
        entries[owner].append(line.text)
    bold = all(
        s.flags & 16 or "bold" in s.font.lower()
        for line in ink
        for s in line.spans
        if s.text.strip()
    )
    values = [clean_text("\n".join(words)) for words in entries]
    return values, bool(values[0] and not any(values[1:]) and bold)


def _categories(bands: list[list[Bbox]], blocks: Sequence[TextBlock]) -> Iterator[PdfTable]:
    left, top, right, bottom = bands[0][0][0], bands[0][0][1], bands[0][-1][2], bands[-1][0][3]
    lines = [
        line
        for b in blocks
        if b.bbox[1] < bottom and b.bbox[3] > top
        for line in b.lines
        if line.text and left <= (line.bbox[0] + line.bbox[2]) / 2 <= right
    ]
    rows = []
    headings = []
    for i, cells in enumerate(bands):
        ink = [
            line for line in lines if cells[0][1] < (line.bbox[1] + line.bbox[3]) / 2 < cells[0][3]
        ]
        row = _row(ink, cells)
        if not row or not any(row[0]):
            return
        if row[1]:
            headings.append(i)
        rows.append(row[0])
    # The bold text at the start of a band names a category spanning the data below.
    # Repeated category headings distinguish this from a normal column-header grid.
    if (
        len(headings) < 2
        or headings[0] != 0
        or sum(sum(bool(c) for c in row) >= 2 for row in rows) < 2
    ):
        return
    for start, end in pairwise([*headings, len(bands)]):
        if end <= start + 1:
            return
    for start, end in pairwise([*headings, len(bands)]):
        body = tuple(tuple(row) for row in rows[start + 1 : end])
        boundaries = {tuple(round(cell[0], 1) for cell in band) for band in bands[start + 1 : end]}
        # Leave the original heading above the grid. An unnamed column may be another list
        # or a field associated with the first; keeping the printed rows preserves both.
        box = (left, bands[start + 1][0][1], right, bands[end - 1][0][3])
        if len(boundaries) != 1:
            yield PdfTable(box, body, 0)
        else:
            yield PdfTable(box, (("",) * len(body[0]), *body))


def category_tables(drawings: Sequence[Shape], blocks: Sequence[TextBlock]) -> Iterator[PdfTable]:
    for bands in _bands(drawings):
        yield from _categories(bands, blocks)
