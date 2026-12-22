"""Runs of short value lines: a week of opening hours, a list of open times, a price list."""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block, is_list_item
from hearth.reply_memo import per_reply_by_identity

_LINK = re.compile(r"\[([^\[\]\n]*)\]\([^\s)]*\)")
_ITEM = re.compile(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+")
_DIGIT = re.compile(r"\d")
_LONG_WORD = re.compile(r"[^\W\d_]{3,}")
_STATEMENT = re.compile(r"^[^\s=]+\s*=\S|[;{}]$|^`[^`]+`$")
_VALUE_CHARS = 48
_VALUE_WORDS = 6
_MIN_LINES = 3
_MAX_RUN = 1000


def _shown(block: Block) -> str:
    text = _LINK.sub(r"\1", block.text.strip())
    return text[m.end() :] if is_list_item(text) and (m := _ITEM.match(text)) else text


def _short(block: Block) -> bool:
    # Link targets can be long; a line longer than this is not a short value line.
    if block.kind != "prose" or len(block.text) > 400 or "\n" in block.text.strip():
        return False
    text = _shown(block)
    if not 0 < len(text) <= _VALUE_CHARS or len(text.split()) > _VALUE_WORDS:
        return False
    # A short sentence ("Queue 12 can drain a full bucket.") and a setting ("RATE=3")
    # are not values; "8 a.m. - 12 a.m." is.
    sentence = text.endswith((".", "!", "?")) and len(_LONG_WORD.findall(text)) >= 3
    return not sentence and not _STATEMENT.search(text)


def value_runs(page: Sequence[Block]) -> dict[int, tuple[int, ...]]:
    """The result is shared between callers: do not change it."""
    return _value_runs(tuple(page))


@per_reply_by_identity
def _value_runs(page: tuple[Block, ...]) -> dict[int, tuple[int, ...]]:
    """Consecutive short lines in one section, at least half of them carrying a number.

    Their labels ("Monday", "Afternoon (PDT)") and values ("8 a.m. - 12 a.m.", "1:00 pm")
    say nothing about a question alone, so the run is read as one passage with the
    label line or heading that names it (zoomcare.com clinic hours and open times).
    """
    runs: dict[int, tuple[int, ...]] = {}
    i = 0
    while i < len(page):
        if not _short(page[i]):
            i += 1
            continue
        j, size = i, 0
        while (
            j < len(page)
            and page[j].path == page[i].path
            and _short(page[j])
            and size + len(page[j].text) <= _MAX_RUN
        ):
            size += len(page[j].text) + 2
            j += 1
        numbered = sum(bool(_DIGIT.search(_shown(page[k]))) for k in range(i, j))
        if j - i >= _MIN_LINES and 2 * numbered >= j - i:
            runs[i] = tuple(range(i, j))
        i = j
    return runs
