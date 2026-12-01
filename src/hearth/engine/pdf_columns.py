"""Locate a page gutter from the touching vertical ranges of neighboring columns."""

from hearth.engine.pdf_structure import TextBlock, heading_level

_ROW = 0.25  # Body sizes within which block tops count as one row.


def _split(
    block: TextBlock,
    gutter: float,
    body: float,
    left_column: list[TextBlock],
    right_column: list[TextBlock],
) -> tuple[TextBlock, ...]:
    # A producer can paint two column labels on the same baseline in one text object.
    # A genuine spanning heading has ink through the gutter, or wraps onto a lower baseline.
    if not (block.bbox[0] < gutter < block.bbox[2] and len(block.lines) == 2):
        return (block,)
    left, right = sorted(block.lines, key=lambda line: line.bbox[0])
    if (
        left.bbox[2] < gutter < right.bbox[0]
        and right.bbox[0] - left.bbox[2] > 2 * body
        and abs(left.bbox[1] - right.bbox[1]) <= body
        and {(s.font, s.size) for s in left.spans if s.text.strip()}
        == {(s.font, s.size) for s in right.spans if s.text.strip()}
        # A pair of footer labels also straddles the gutter. Only split two labels
        # when they actually lead into material directly below in both columns.
        and all(
            any(
                -body <= b.bbox[1] - line.bbox[3] <= 4 * body
                and b.bbox[0] <= line.bbox[2]
                and b.bbox[2] >= line.bbox[0]
                for b in side
            )
            for line, side in ((left, left_column), (right, right_column))
        )
    ):
        return tuple(TextBlock(bbox=line.bbox, lines=(line,)) for line in (left, right))
    return (block,)


def _has_body(block: TextBlock) -> bool:
    # Tables arrive as rectangles. For text, require a line of prose; short plot
    # and equation labels beside one another have no independent reading column.
    return not block.lines or any(sum(c.isalpha() for c in line.text) >= 15 for line in block.lines)


def _columns(
    blocks: tuple[TextBlock, ...], width: float, body: float
) -> tuple[tuple[TextBlock, ...], float] | None:
    middle = width / 2
    # Require text or a table occupying a substantial part of each side. Short numeric
    # fields and marginal labels do not supply evidence for independent reading columns.
    left = [
        b for b in blocks if b.bbox[0] < width * 0.3 and width * 0.33 < b.bbox[2] < width * 0.67
    ]
    right = [
        b for b in blocks if width * 0.33 < b.bbox[0] < width * 0.67 and b.bbox[2] > width * 0.7
    ]
    if not left or not right:
        return None
    end = max(b.bbox[2] for b in left)
    start = min(b.bbox[0] for b in right)
    if not 0 < start - end < width * 0.18:
        return None
    left = [b for b in left if _has_body(b)]
    right = [b for b in right if _has_body(b)]
    if not left or not right:
        return None
    gutter = (end + start) / 2
    split = tuple(part for b in blocks for part in _split(b, gutter, body, left, right))
    if end <= middle <= start and len(split) == len(blocks):
        return None  # The original midpoint already orders this page.
    # Long lines on alternating sides of a single-column page are not two columns.
    # Sort and sweep intervals rather than comparing every pair on a dense page.
    a = iter(sorted(left, key=lambda b: b.bbox[1]))
    b = iter(sorted(right, key=lambda b: b.bbox[1]))
    west, east = next(a, None), next(b, None)
    last_bottom = float("-inf")
    coverage = 0.0
    while west is not None and east is not None:
        top = max(west.bbox[1], east.bbox[1], last_bottom)
        bottom = min(west.bbox[3], east.bbox[3])
        if bottom - top >= body * 0.45:
            coverage += bottom - top
            last_bottom = bottom
            # Two labels on a diagram can share one baseline. Independent columns
            # continue below it, or contain an already established table rectangle.
            if (
                coverage >= body * 1.5
                or len(split) > len(blocks)
                or not west.lines
                or not east.lines
            ):
                return split, gutter
        if west.bbox[3] < east.bbox[3]:
            west = next(a, None)
        else:
            east = next(b, None)
    return None


def _top_down(blocks: list[TextBlock], body: float) -> list[TextBlock]:
    """Blocks top to bottom; blocks whose tops share a row read left to right."""
    rows: list[list[TextBlock]] = []
    for block in sorted(blocks, key=lambda b: (b.bbox[1], b.bbox[0])):
        # Fonts differ in ascent, so a bullet's top can sit below its item's (RFC 9110 13.2.2).
        if rows and block.bbox[1] - rows[-1][0].bbox[1] < body * _ROW:
            rows[-1].append(block)
        else:
            rows.append([block])
    return [block for row in rows for block in sorted(row, key=lambda b: b.bbox[0])]


def ordered(blocks: tuple[TextBlock, ...], width: float, body: float) -> tuple[TextBlock, ...]:
    # Split reading bands at full-width text/headings, then read each column top to bottom.
    middle = width / 2
    measured = _columns(blocks, width, body)
    if measured:
        blocks, middle = measured
        right_start = middle
    else:
        right_start = middle * 0.95
        right = any(b.bbox[0] >= right_start for b in blocks)
        left = any(b.bbox[2] < middle * 1.05 and not heading_level(b, body) for b in blocks)
        if not right or not left:
            return tuple(_top_down(list(blocks), body))
    # A divider and the blocks below it open the next band. Sort once, keeping
    # page furniture and spanning titles outside the column bodies.
    result: list[TextBlock] = []
    band: list[TextBlock] = []

    def spanning(b: TextBlock) -> bool:
        return b.bbox[0] < middle < b.bbox[2]

    by_top = sorted(blocks, key=lambda b: (b.bbox[1], not spanning(b)))
    for block in [*by_top, None]:
        if block is not None and not spanning(block):
            band.append(block)
            continue
        result.extend(_top_down([b for b in band if b.bbox[0] < right_start], body))
        result.extend(_top_down([b for b in band if b.bbox[0] >= right_start], body))
        band = []
        if block is not None:
            result.append(block)
    return tuple(result)
