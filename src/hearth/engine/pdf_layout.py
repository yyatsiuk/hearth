"""Group positioned PDF characters into spans, lines and paragraph blocks.

PDFium reports characters, not lines. The structure heuristics downstream were tuned on the
lines and blocks MuPDF's text device built, so this follows its rules, measured on it:
characters arrive in content order; one within 0.8 font sizes of the baseline continues the
line, a sideways jump of 0.8 sizes or more starts a new line, a baseline step of up to 1.5
sizes starts a new line in the same block unless that line starts right of the line above
(a new paragraph), and anything further (or a new direction) starts a block.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import NamedTuple

from hearth.engine.pdf_structure import Line, Span, TextBlock

_BASELINE = 0.8  # Sizes off the baseline a character may sit and still continue the line.
_SPACE = 0.15  # A forward gap this wide (in sizes) reads as a word space.
_HINTED = 0.05  # Sizes; a narrower gap is no word space even where PDFium generated one.
_GAP = 0.8  # A gap this wide along the line splits it: table cells, columns, field values.
_PARAGRAPH = 1.5  # A baseline step beyond this many sizes opens a new block (paragraph).
_PARALLEL = 0.999  # Writing directions whose dot product is below this are different lines.
_SAME_SPOT = 0.01  # Points apart at which two characters share an origin.
_INDENT = 0.5  # Points a next line may start right of the line above and stay in its block.
_MARKERS = frozenset("•·*")  # List bullets whose items keep their indented continuation.


class Glyph(NamedTuple):
    """One character in top-left page coordinates; the box spans the font's full height."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    ox: float  # Baseline origin.
    oy: float
    size: float
    style: int  # Index into the page's styles.
    dx: float  # Unit writing direction.
    dy: float
    synthetic: bool = False  # A word space inferred from the gap, not drawn.
    gap: bool = False  # PDFium saw a word break before this glyph.


@dataclass(frozen=True, slots=True)
class Style:
    font: str
    flags: int  # MuPDF's span flags: 2 italic, 4 serif, 8 monospaced, 16 bold.


class _Step(Enum):
    SAME = auto()
    SPACE = auto()
    LINE = auto()  # A jump along the baseline: the next cell, column or field value.
    BELOW = auto()  # A step to the next baseline, within paragraph spacing.
    BLOCK = auto()


def _step(pen: tuple[float, float], last: Glyph, glyph: Glyph) -> _Step:
    if glyph.dx * last.dx + glyph.dy * last.dy < _PARALLEL:
        return _Step.BLOCK
    if abs(glyph.ox - last.ox) < _SAME_SPOT and abs(glyph.oy - last.oy) < _SAME_SPOT:
        # A ligature split into characters ("ffi") shares one origin. PDFium already drops
        # text objects restroked for fake bold, so a repeat here is a real "ff" (pdf-gfs).
        return _Step.SAME
    delta_x, delta_y = glyph.ox - pen[0], glyph.oy - pen[1]
    along = glyph.dx * delta_x + glyph.dy * delta_y
    across = abs(glyph.dx * delta_y - glyph.dy * delta_x)
    size = glyph.size
    if across < size * _BASELINE:
        if abs(along) < size * _SPACE:
            spaced = last.text.isspace() or glyph.text.isspace()
            # Loose boxes include glyph overhang ("f"), which narrows the measured gap; there
            # a space PDFium generated decides (pdf-raft "of reaching", pdf-cam "of the"), but
            # not over a hairline gap (pdf-gfs "chunkservers", pdf-arxiv "PE(pos,2i)").
            hinted = glyph.gap and along >= size * _HINTED
            return _Step.SPACE if hinted and not spaced else _Step.SAME
        if abs(along) < size * _GAP:
            # A real space on either side already separates the words.
            spaced = last.text.isspace() or glyph.text.isspace()
            return _Step.SPACE if along > 0 and not spaced else _Step.SAME
        return _Step.LINE
    return _Step.BELOW if across <= size * _PARAGRAPH else _Step.BLOCK


def _indented(start: Glyph, glyph: Glyph) -> bool:
    """A next line starting right of the line above opens a paragraph, unless that line is a
    numbered or bulleted item whose wrapped text hangs indented (MuPDF's rule)."""
    if start.text[:1].isdigit() or start.text in _MARKERS:
        return False
    along = (glyph.ox - start.ox) * glyph.dx + (glyph.oy - start.oy) * glyph.dy
    return along > _INDENT


def _space(pen: tuple[float, float], glyph: Glyph) -> Glyph:
    return glyph._replace(
        text=" ",
        x0=min(pen[0], glyph.ox),
        x1=max(pen[0], glyph.ox),
        ox=pen[0],
        oy=pen[1],
        synthetic=True,
        gap=False,
    )


def _pen(glyph: Glyph) -> tuple[float, float]:
    """Where the glyph ends: the far edge of its box along the writing direction."""
    if abs(glyph.dx) >= abs(glyph.dy):
        # A ligature split into characters shares one origin; the last part ends the glyph.
        advance = (
            (glyph.x1 - glyph.ox) / glyph.dx if glyph.dx > 0 else (glyph.x0 - glyph.ox) / glyph.dx
        )
    else:
        advance = (
            (glyph.y1 - glyph.oy) / glyph.dy if glyph.dy > 0 else (glyph.y0 - glyph.oy) / glyph.dy
        )
    return glyph.ox + advance * glyph.dx, glyph.oy + advance * glyph.dy


def group(glyphs: Iterable[Glyph]) -> list[list[list[Glyph]]]:
    """Blocks of lines of glyphs, with word spaces inserted where the gaps imply them."""
    blocks: list[list[list[Glyph]]] = []
    pen = (0.0, 0.0)
    last: Glyph | None = None
    for glyph in glyphs:
        step = _Step.BLOCK if last is None else _step(pen, last, glyph)
        if step is _Step.BELOW:
            step = _Step.BLOCK if _indented(blocks[-1][-1][0], glyph) else _Step.LINE
        if step is _Step.BLOCK:
            blocks.append([[glyph]])
        elif step is _Step.LINE:
            blocks[-1].append([glyph])
        else:
            if step is _Step.SPACE:
                blocks[-1][-1].append(_space(pen, glyph))
            blocks[-1][-1].append(glyph)
        pen = _pen(glyph)
        last = glyph
    return blocks


def _bbox(glyphs: Sequence[Glyph]) -> tuple[float, float, float, float]:
    if len(glyphs) == 1:
        return glyphs[0][1:5]  # x0, y0, x1, y1
    return _union(g[1:5] for g in glyphs)


def _separator(glyphs: list[Glyph], index: int) -> bool:
    """A synthesized space between two styles, such as a bold field name and its value."""
    if not 0 < index < len(glyphs) - 1 or not glyphs[index].synthetic:
        return False
    before, after = glyphs[index - 1], glyphs[index + 1]
    return (before.style, before.size) != (after.style, after.size)


def _cuts(glyphs: list[Glyph]) -> list[int]:
    """Where spans start. A span is a run of one font and size; a space between two styles
    stands alone, as MuPDF emitted it (the field tables in pdf-raft), so the value's span
    starts where its text does."""
    cuts = [0]
    key = (glyphs[0].style, glyphs[0].size)
    for index in range(1, len(glyphs)):
        glyph = glyphs[index]
        here = (glyph.style, glyph.size)
        if (
            here != key
            or (glyph.synthetic and _separator(glyphs, index))
            or (glyphs[index - 1].synthetic and _separator(glyphs, index - 1))
        ):
            cuts.append(index)
            key = here
    return cuts


def _line(glyphs: list[Glyph], styles: Sequence[Style]) -> Line:
    spans: list[Span] = []
    cuts = _cuts(glyphs)
    for start, end in zip(cuts, [*cuts[1:], len(glyphs)], strict=True):
        run = glyphs[start:end]
        style = styles[run[0].style]
        spans.append(
            Span.model_construct(
                bbox=_bbox(run),
                text="".join(g.text for g in run),
                size=run[0].size,
                font=style.font,
                flags=style.flags,
            )
        )
    return Line.model_construct(bbox=_union(span.bbox for span in spans), spans=tuple(spans))


def _union(boxes: Iterable[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    x0s, y0s, x1s, y1s = zip(*boxes, strict=True)
    return min(x0s), min(y0s), max(x1s), max(y1s)


def text_blocks(glyphs: Iterable[Glyph], styles: Sequence[Style]) -> tuple[TextBlock, ...]:
    result = []
    for block in group(glyphs):
        lines = tuple(_line(line, styles) for line in block)
        # Values built here are well-formed by construction; validation would only cost time.
        result.append(
            TextBlock.model_construct(bbox=_union(line.bbox for line in lines), lines=lines)
        )
    return tuple(result)
