"""Turn recognised text lines into the paragraph blocks the PDF text layer would give.

An OCR engine reports lines with boxes and no fonts. Grouping them into blocks lets the
same reading-order, heading and list rules run on a scanned page as on a born-digital one.
Ratios were measured on Apple Vision's boxes for Helvetica, Times and Courier at 7-14 pt.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

from hearth.engine.pdf_frame import Bbox
from hearth.engine.pdf_structure import Line, Span, TextBlock

_SIZE = 1.1  # A recognised line box is about 1.1 font sizes tall.
_ROW = 0.5  # Line heights apart at which two pieces still share a row.
_WORD = 1.5  # Line heights of gap within a row that still read as one line of prose.
_PARAGRAPH = 1.4  # Typical line steps beyond which the next line opens a new block.
_INDENT = 1.0  # Line heights a line may start right of the line above and stay in its block.


@dataclass(frozen=True, slots=True)
class OcrLine:
    text: str
    bbox: Bbox  # Top-left page coordinates in points.
    confidence: float


def _union(boxes: Sequence[Bbox]) -> Bbox:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _rows(lines: Sequence[OcrLine], height: float) -> list[list[OcrLine]]:
    """Pieces in engine order; a piece just right of the last one on its row joins it."""
    rows: list[list[OcrLine]] = []
    for line in lines:
        last = rows[-1][-1] if rows else None
        if (
            last
            and abs(line.bbox[1] - last.bbox[1]) < height * _ROW
            and -height < line.bbox[0] - last.bbox[2] < height * _WORD
        ):
            rows[-1].append(line)
        else:
            rows.append([line])
    return rows


def _step(row: list[OcrLine], previous: list[OcrLine]) -> float:
    return row[0].bbox[1] - previous[0].bbox[1]


def _overlaps(row: list[OcrLine], block: list[list[OcrLine]]) -> bool:
    left = min(r[0].bbox[0] for r in block)
    right = max(r[-1].bbox[2] for r in block)
    return row[0].bbox[0] < right and row[-1].bbox[2] > left


def _typical_step(rows: list[list[OcrLine]], height: float) -> float:
    # Single- and double-spaced pages differ twofold, so the gap is judged against the page.
    steps = [
        _step(row, previous)
        for previous, row in pairwise(rows)
        if 0 < _step(row, previous) <= height * 3
    ]
    return median(steps) if steps else height * 1.2


def _blocks(rows: list[list[OcrLine]], height: float) -> list[list[list[OcrLine]]]:
    typical = _typical_step(rows, height)
    blocks: list[list[list[OcrLine]]] = []
    for row in rows:
        block = blocks[-1] if blocks else None
        if (
            block
            and 0 < _step(row, block[-1]) <= typical * _PARAGRAPH
            and _overlaps(row, block)
            and row[0].bbox[0] - block[-1][0].bbox[0] <= height * _INDENT
        ):
            block.append(row)
        else:
            blocks.append([row])
    return blocks


def _text_block(block: list[list[OcrLine]]) -> TextBlock:
    size = round(median(p.bbox[3] - p.bbox[1] for row in block for p in row) / _SIZE * 2) / 2
    lines = tuple(
        Line(
            bbox=_union([piece.bbox for piece in row]),
            spans=tuple(
                Span(bbox=piece.bbox, text=(" " if index else "") + piece.text.strip(), size=size)
                for index, piece in enumerate(row)
            ),
        )
        for row in block
    )
    return TextBlock(bbox=_union([line.bbox for line in lines]), lines=lines)


def ocr_blocks(lines: Sequence[OcrLine]) -> tuple[TextBlock, ...]:
    """Paragraph blocks from recognised lines given in the engine's reading order."""
    kept = [line for line in lines if line.text.strip() and line.bbox[3] > line.bbox[1]]
    if not kept:
        return ()
    height = median(line.bbox[3] - line.bbox[1] for line in kept)
    return tuple(_text_block(block) for block in _blocks(_rows(kept, height), height))
