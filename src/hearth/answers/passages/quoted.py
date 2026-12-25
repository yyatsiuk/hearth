"""Text a question puts in quotes or backticks, found word for word on the page.

A question that quotes the first line of a code block points at one place. Ranked by its
words, that place lost to the section a function name in the quotation headed, or to
passages that used the same words more often (two API references, 2026-12-25).
"""

import re
from bisect import bisect_right
from itertools import accumulate

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.literal import text_read

# A single quote opens after a space or a bracket; anywhere else it is an apostrophe.
_QUOTATION = re.compile(
    r'`([^`]+)`|"([^"]+)"|\u201c([^\u201d]+)\u201d|\u201e([^\u201c\u201d]+)[\u201c\u201d]|\u00ab([^\u00bb]+)\u00bb'
    r"|(?<![^\s(\[{:])'(.+?)'(?!\w)"
)
_WRITTEN = re.compile(r"\\+(?:u([0-9a-fA-F]{4})|[ntr])")  # an escape spelled out in characters
_PRIVATE = re.compile(r"[\ue000-\uf8ff`]")  # icon glyphs, and code marks around a word
_FENCE = re.compile(r"^\s*(?:```|~~~).*$", re.M)
# Shorter text, one word, or text the page prints all over points at no one place.
_MIN_CHARS = 12
_MAX_PLACES = 3


def _flat(text: str) -> str:
    text = _WRITTEN.sub(lambda m: chr(int(m[1], 16)) if m[1] else " ", text)
    return " ".join(_PRIVATE.sub("", text).split())


def _quotations(query: str) -> tuple[str, ...]:
    found = (_flat(next(filter(None, m.groups()), "")) for m in _QUOTATION.finditer(query))
    return tuple(dict.fromkeys(q for q in found if len(q) >= _MIN_CHARS and " " in q))


def _places(text: str, quoted: str) -> list[int]:
    before = r"(?<!\w)" if quoted[0].isalnum() else ""
    after = r"(?!\w)" if quoted[-1].isalnum() else ""
    return [m.start() for m in re.finditer(before + re.escape(quoted) + after, text)]


def quoted_groups(page: tuple[Block, ...], query: str) -> tuple[tuple[int, ...], ...]:
    """The blocks that hold each quotation of the question; a long one can span several."""
    if not (quotations := _quotations(query)):
        return ()
    # Each block ends in the space that joins it to the next one.
    parts = [_flat(text_read(_FENCE.sub("", block.text))) for block in page]
    starts = list(accumulate((len(p) + 1 for p in parts if p), initial=0))
    indices = [i for i, p in enumerate(parts) if p]
    text = " ".join(p for p in parts if p)
    groups: dict[tuple[int, ...], None] = {}
    for quoted in quotations:
        places = _places(text, quoted)
        if len(places) > _MAX_PLACES:
            continue
        for at in places:
            first = bisect_right(starts, at) - 1
            last = bisect_right(starts, at + len(quoted) - 1) - 1
            groups[tuple(indices[first : last + 1])] = None
    return tuple(groups)
