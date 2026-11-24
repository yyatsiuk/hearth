"""Identify candidate regions before assigning any positioned text to cells."""

import re
from collections.abc import Iterable, Sequence
from itertools import pairwise

from hearth.engine.pdf_frame import Bbox
from hearth.engine.pdf_structure import TextBlock

# Numbered captions delimit a table or figure, including when the caption itself wraps.
_CAPTION = re.compile(
    r"^(table|fig(?:ure)?)[. ]+([A-Z]?\d+|[IVXLCDM]+)\b(?=\s|[.:|\u2014\u2013-]|$)", re.I
)


def _row_regions(blocks: tuple[TextBlock, ...], body: float) -> Iterable[list[TextBlock]]:
    """Consecutive blocks of cell fragments in a single page column."""
    region: list[TextBlock] = []
    for block in blocks:
        # A block must contain side-by-side text; ordinary multiline paragraphs bound the region.
        paired = any(
            b.bbox[0] > a.bbox[2] and abs(b.bbox[1] - a.bbox[1]) < body * 0.4
            for a, b in pairwise(block.lines)
        )
        paired = paired and not _CAPTION.match(block.lines[0].text)
        if region:
            last = region[-1].bbox
            # Nearby rows share a horizontal extent. A return up-page starts another page column.
            if not paired or not (
                -body * 0.3 <= block.bbox[1] - last[3] <= body * 1.8
                and last[0] < block.bbox[2]
                and block.bbox[0] < last[2]
            ):
                yield region
                region = []
        if paired:
            region.append(block)
    if region:
        yield region


def captions(blocks: Sequence[TextBlock]) -> tuple[tuple[Bbox, str], ...]:
    return tuple(
        (b.bbox, m[1].lower()) for b in blocks if b.lines and (m := _CAPTION.match(b.lines[0].text))
    )


def caption_kind(box: Bbox, labels: Sequence[tuple[Bbox, str]], size: float) -> str:
    # A nearby caption in the same column distinguishes open two-column tables from aligned prose.
    matches = []
    for (left, top, right, bottom), kind in labels:
        if left >= box[2] or right <= box[0]:
            continue
        gap = max(top - box[3], box[1] - bottom)
        if 0 <= gap <= size * 3:
            matches.append(kind)
    # A figure caption above and a table caption below leave geometry to decide.
    return matches[0] if len(matches) == 1 else ""


def text_regions(
    blocks: tuple[TextBlock, ...], labels: Sequence[tuple[Bbox, str]], body: float
) -> Iterable[tuple[list[TextBlock], bool]]:
    for region in _row_regions(blocks, body):
        yield region, False
    if not any(kind == "table" for _, kind in labels):
        return
    # Some producers paint one entire column before starting the next. A worded caption and
    # repeated baselines keep parallel page columns out of this second discovery path.
    i = 0
    while i < len(blocks):
        first = blocks[i]
        i += 1
        if len(first.lines) < 3 or any(len(line.text.split()) > 6 for line in first.lines):
            continue
        left, top, right, bottom = first.bbox
        region = [first]
        for j in range(i, len(blocks)):
            block = blocks[j]
            x0, y0, x1, y1 = block.bbox
            if not (first.bbox[2] < x0 and top - body * 0.3 <= y0 and y1 <= bottom + body * 0.3):
                break
            # A new column starts at header height; a sparse column can resume lower down.
            if x0 > right and abs(y0 - top) > body * 0.3:
                break
            region.append(block)
            right = max(right, x1)
        if len(region) > 1 and caption_kind((left, top, right, bottom), labels, body) == "table":
            yield region, True
            i += len(region) - 1
