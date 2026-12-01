"""Group positioned PDF characters into spans, lines and paragraph blocks.

PDFium reports characters, not lines. The structure heuristics downstream were tuned on the
lines and blocks MuPDF's text device built, so this follows its rules, measured on it:
characters arrive in content order; one within 0.8 font sizes of the baseline continues the
line, a sideways jump of 0.8 sizes or more starts a new line, a baseline step of up to 1.5
sizes starts a new line in the same block unless that line starts right of the line above
(a new paragraph), and anything further (or a new direction) starts a block.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from html import escape
from itertools import pairwise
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


def _stacked_scripts(line: list[Glyph], glyph: Glyph) -> bool:
    """A raised and a lowered index can start at the same position after one base."""
    index = len(line) - (2 if line[-1].text.isspace() else 1)
    if index < 1:
        return False
    base, first = line[index - 1], line[index]
    along = (glyph.ox - first.ox) * glyph.dx + (glyph.oy - first.oy) * glyph.dy
    return abs(along) <= _INDENT and _script_offset(first, base) * _script_offset(glyph, base) < 0


def group(glyphs: Iterable[Glyph]) -> list[list[list[Glyph]]]:
    """Blocks of lines of glyphs, with word spaces inserted where the gaps imply them."""
    blocks: list[list[list[Glyph]]] = []
    pen = (0.0, 0.0)
    last: Glyph | None = None
    for glyph in glyphs:
        step = _Step.BLOCK if last is None else _step(pen, last, glyph)
        if step is _Step.BELOW:
            line = blocks[-1][-1]
            if _stacked_scripts(line, glyph):
                step = _Step.SAME
            else:
                step = _Step.BLOCK if _indented(line[0], glyph) else _Step.LINE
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


def _column_start(lines: list[list[Glyph]], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    start, below = lines[index][0], lines[index + 1][0]
    return (
        abs(below.ox - start.ox) <= _INDENT
        and start.size * _BASELINE < below.oy - start.oy <= start.size * _PARAGRAPH
    )


def _columns(lines: list[list[Glyph]], run: list[int]) -> Iterable[tuple[list[int], bool]]:
    """Separate aligned columns unless consecutive body fragments enclose later-painted text."""
    places = {index: place for place, index in enumerate(run)}
    start, filled_through = 0, -1
    for place, index in enumerate(run):
        if place > filled_through and place and _column_start(lines, index):
            yield run[start:place], filled_through >= start
            start = place
        closing = places.get(index + 1, -1)
        if closing > place + 1 and all(i > index + 1 for i in run[place + 1 : closing]):
            filled_through = max(filled_through, closing)
    yield run[start:], filled_through >= start


def _inline_runs(lines: list[list[Glyph]], row: list[int]) -> Iterable[tuple[list[int], bool]]:
    """Groups of physically adjoining line fragments, in reading order on one baseline."""
    run: list[int] = []
    for index in sorted(row, key=lambda i: lines[i][0].ox):
        start = lines[index][0]
        if run:
            end = lines[run[-1]][-1]
            gap = start.ox - end.x1
            size = min(start.size, end.size)
            # Only allow an overhang or a word space between the pieces of an inline run.
            if not -size * 0.1 <= gap <= size * 0.4:
                yield from _columns(lines, run)
                run = []
        run.append(index)
    yield from _columns(lines, run)


def _late_text(lines: list[list[Glyph]], run: list[int], bounded: bool) -> bool:
    if len(run) < 2 or run == list(range(run[0], run[0] + len(run))):
        return False
    parts = ["".join(g.text for g in lines[i]).strip() for i in run]
    if not all(parts) or not any(ch.isalpha() for text in parts for ch in text):
        return False  # Standalone spaces and matrix delimiters are not interposed words.
    if bounded:
        return True  # A later text run fills a hole between consecutive pieces of the body.
    # At a line's edge there is no second piece enclosing the hole. Require a wrapping
    # line across the join, or a printed boundary that touches the adjoining run.
    for left, right in pairwise(run):
        first = min(left, right)
        end, start = lines[left][-1], lines[right][0]
        if abs(start.ox - end.x1) <= min(start.size, end.size) * 0.1:
            spaced = end.text.isspace() or start.text.isspace()
            bracket = end.text == "]" or start.text == "["
            if (spaced and end.style != start.style) or bracket:
                return True  # A printed space flush with another face, or a citation.
        seam = (end.x1 + start.ox) / 2
        base = lines[first][0]
        if first + 1 < len(lines):
            after = lines[first + 1]
            step = after[0].oy - base.oy
            margin = base.size * 0.5
            if (
                base.size * _BASELINE < step <= base.size * _PARAGRAPH
                and after[0].ox + margin < seam < after[-1].x1 - margin
            ):
                return True
    return False


def _inline_order(blocks: list[list[list[Glyph]]]) -> list[list[list[Glyph]]]:
    """Put words painted in a later pass back into their lines (RFC 9110 requirements and
    citations). Sorting the whole page by position would interleave neighboring columns."""
    lines = [line for block in blocks for line in block]
    rows: defaultdict[float, list[int]] = defaultdict(list)
    for i, line in enumerate(lines):
        first, last = line[0], line[-1]
        if first.dx >= _PARALLEL and last.dx >= _PARALLEL and abs(first.oy - last.oy) < _SAME_SPOT:
            rows[round(first.oy, 2)].append(i)
    replacements: dict[int, list[Glyph]] = {}
    for row in rows.values():
        if len(row) < 2:
            continue
        for run, bounded in _inline_runs(lines, row):
            if _late_text(lines, run, bounded):
                for i in run:
                    replacements[i] = []
                replacements[min(run)] = [glyph for i in run for glyph in lines[i]]
    if not replacements:
        return blocks
    # Rebuild paragraphs now that each piece of the line is back in place.
    return group(glyph for i, line in enumerate(lines) for glyph in replacements.get(i, line))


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
            # Adjacent superscript and subscript runs can have exactly the same font and size.
            or abs(
                (glyph.oy - glyphs[index - 1].oy) * glyph.dx
                - (glyph.ox - glyphs[index - 1].ox) * glyph.dy
            )
            > glyph.size * 0.15
            or (glyph.synthetic and _separator(glyphs, index))
            or (glyphs[index - 1].synthetic and _separator(glyphs, index - 1))
        ):
            cuts.append(index)
            key = here
    return cuts


_DIGITS = "0123456789+-\u2212"
_RAISED = str.maketrans(_DIGITS, "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻")
_LOWERED = str.maketrans(_DIGITS, "₀₁₂₃₄₅₆₇₈₉₊₋₋")


def _script_offset(glyph: Glyph, base: Glyph) -> float:
    # Both a smaller face and a displaced baseline distinguish scripts from font changes.
    offset = (base.oy - glyph.oy) * glyph.dx - (base.ox - glyph.ox) * glyph.dy
    if glyph.size > base.size * 0.86 or abs(offset) < base.size * 0.14:
        return 0
    return offset


def _script(text: str, offset: float) -> str:
    core = text.strip()
    if core and all(c in _DIGITS for c in core):
        value = core.translate(_RAISED if offset > 0 else _LOWERED)
    elif any(ch.isalnum() for ch in core):
        # Unicode has no complete script alphabet; markup preserves a compound index's scope.
        tag = "sup" if offset > 0 else "sub"
        value = f"<{tag}>{escape(core)}</{tag}>"
    else:
        return text  # A standalone footnote asterisk or dagger already reads as a marker.
    return text.replace(core, value, 1)


def _scripts(runs: Sequence[tuple[str, float]]) -> list[str]:
    """Each run's text, with adjacent runs displaced the same way written as one script."""
    texts = [text for text, _ in runs]
    start = 0
    while start < len(runs):
        side = (runs[start][1] > 0) - (runs[start][1] < 0)
        end = start + 1
        while side and end < len(runs) and (runs[end][1] > 0) - (runs[end][1] < 0) == side:
            end += 1
        core = "".join(texts[start:end]).strip()
        if side and (end - start == 1 or all(c in _DIGITS for c in core)):
            texts[start:end] = [_script(text, offset) for text, offset in runs[start:end]]
        elif side and any(ch.isalnum() for ch in core):
            # An exponent set in two fonts (a variable, then a sign or digit) is one exponent.
            tag = "sup" if side > 0 else "sub"
            parts = [escape(text) for text in texts[start:end]]
            inked = [i for i, part in enumerate(parts) if part.strip()]
            head = parts[inked[0]]
            lead = len(head) - len(head.lstrip())
            parts[inked[0]] = f"{head[:lead]}<{tag}>{head[lead:]}"
            tail = parts[inked[-1]]
            parts[inked[-1]] = f"{tail.rstrip()}</{tag}>{tail[len(tail.rstrip()) :]}"
            texts[start:end] = parts
        start = end
    return texts


# PDF layout can join adjacent right-aligned numbers across a normal word space.
_THOUSANDS = re.compile(r"\d{3}(?!\d)")
_NUMBER_GAP = re.compile(r"(?<=\d)\s+(?=[<>+\u2212.\d-])")


def _numeric_fields(glyphs: list[Glyph], text: str) -> tuple[tuple[float, float, str], ...]:
    # Only an inferred gap may split fields. A printed space, or a three-digit thousands
    # group even with optical spacing, belongs to the number until proven otherwise.
    gaps = [
        m
        for m in _NUMBER_GAP.finditer(text)
        if glyphs[m.start()].synthetic and not _THOUSANDS.match(text, m.end())
    ]

    if not gaps:
        return ()
    # PDFium supplies one Unicode character per glyph; never infer widths from string length.
    starts = [0, *(m.end() for m in gaps)]
    ends = [*(m.start() for m in gaps), len(glyphs)]
    return tuple(
        (glyphs[a].x0, glyphs[b - 1].x1, text[a:b]) for a, b in zip(starts, ends, strict=True)
    )


def _figure_words(glyphs: list[Glyph], text: str) -> tuple[tuple[float, float, str], ...]:
    # Accounting prefixes and percentages sometimes land in the previous extracted line.
    if not (
        text.rstrip()[-1:].isdigit() or re.match(r"\s*[$€£¥(\d.+\u2212\u2013\u2014-]", text)
    ) or not any(c.isspace() for c in text.strip()):
        return ()
    return tuple(
        (glyphs[m.start()].x0, glyphs[m.end() - 1].x1, m[0]) for m in re.finditer(r"\S+", text)
    )


def _line(glyphs: list[Glyph], styles: Sequence[Style]) -> Line:
    spans: list[Span] = []
    cuts = _cuts(glyphs)
    # A leading footnote marker takes its baseline from the definition that follows it.
    base = max((glyphs[start] for start in cuts), key=lambda g: g.size)
    bounds = list(zip(cuts, [*cuts[1:], len(glyphs)], strict=True))
    runs: list[tuple[str, float]] = []
    for start, _end in bounds:
        glyph = glyphs[start]
        text = "".join(g.text for g in glyphs[start:_end])
        offset = _script_offset(glyph, base) if glyph.size < base.size else 0
        if not offset and text.strip():
            base = glyph
        runs.append((text, offset))
    for (start, end), text in zip(bounds, _scripts(runs), strict=True):
        run = glyphs[start:end]
        style = styles[run[0].style]
        spans.append(
            Span.model_construct(
                bbox=_bbox(run),
                text=text,
                size=run[0].size,
                font=style.font,
                flags=style.flags,
            )
        )
    text = "".join(s.text for s in spans)
    # Markup can change text offsets; only use character positions for an unmodified run.
    fields = _numeric_fields(glyphs, text) if len(text) == len(glyphs) else ()
    return Line.model_construct(
        bbox=_union(s.bbox for s in spans),
        spans=tuple(spans),
        numeric_fields=fields,
        figure_words=_figure_words(glyphs, text) if len(text) == len(glyphs) else (),
    )


def _union(boxes: Iterable[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    x0s, y0s, x1s, y1s = zip(*boxes, strict=True)
    return min(x0s), min(y0s), max(x1s), max(y1s)


def text_blocks(glyphs: Iterable[Glyph], styles: Sequence[Style]) -> tuple[TextBlock, ...]:
    result = []
    for block in _inline_order(group(glyphs)):
        lines = tuple(_line(line, styles) for line in block)
        # Values built here are well-formed by construction; validation would only cost time.
        result.append(
            TextBlock.model_construct(bbox=_union(line.bbox for line in lines), lines=lines)
        )
    return tuple(result)
