"""Compose overprinted accent marks before PDF content order turns them into separate words."""

import unicodedata
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator

from hearth.engine.pdf_layout import Glyph

# Spacing forms that represent an accent of their own, with no letter (TeX's ring above).
_ABOVE = dict(
    zip("˚´¨ˇ˘˙˜¯˝ˆ", "\u030a\u0301\u0308\u030c\u0306\u0307\u0303\u0304\u030b\u0302", strict=True)  # noqa: RUF001
)
_ABOVE.update({mark: mark for mark in _ABOVE.values()})


def _center(glyph: Glyph) -> float:
    return (glyph.x0 + glyph.x1) / 2


def _bases(
    mark: Glyph, centers: list[float], bases: list[tuple[float, int]], glyphs: list[Glyph]
) -> Iterator[int]:
    # A spacing accent sits centered over the letter, on or just above its baseline.
    tolerance = mark.size * 0.12
    center = _center(mark)
    start = bisect_left(centers, center - tolerance)
    end = bisect_right(centers, center + tolerance)
    for i in range(start, end):
        _, index = bases[i]
        base = glyphs[index]
        if (
            0.8 * mark.size <= base.size <= 1.25 * mark.size
            and -0.02 * mark.size <= base.oy - mark.oy <= 0.35 * mark.size
            and base.x0 <= center <= base.x1
        ):
            yield index


def compose_accents(glyphs: list[Glyph]) -> list[Glyph]:
    """Only an unambiguous base and one mark are combined; preserve separate spacing marks."""
    marks = [i for i, glyph in enumerate(glyphs) if glyph.text in _ABOVE and glyph.dx > 0.999]
    if not marks:
        return glyphs
    bases = sorted(
        (_center(g), i)
        for i, g in enumerate(glyphs)
        if g.text.isalpha() and g.text not in _ABOVE and g.dx > 0.999
    )
    centers = [x for x, _ in bases]
    pairs: defaultdict[int, list[tuple[int, str]]] = defaultdict(list)
    for i in marks:
        candidates = _bases(glyphs[i], centers, bases, glyphs)
        base = next(candidates, None)
        if base is not None and next(candidates, None) is None:
            # TeX draws the dotless forms below an accent to avoid printing two dots.
            letter = {"\u0131": "i", "\u0237": "j"}.get(glyphs[base].text, glyphs[base].text)
            combined = unicodedata.normalize("NFC", letter + _ABOVE[glyphs[i].text])
            pairs[base].append((i, combined))
    replacements = {base: pair[0][1] for base, pair in pairs.items() if len(pair) == 1}
    removed = {pairs[base][0][0] for base in replacements}
    result: list[Glyph] = []
    for i, glyph in enumerate(glyphs):
        if i in replacements:
            # x with a circumflex has no precomposed character. Like the pieces of a
            # ligature, both code points belong at the original letter's position.
            result.extend(glyph._replace(text=ch) for ch in replacements[i])
        elif i not in removed:
            result.append(glyph)
    return result
