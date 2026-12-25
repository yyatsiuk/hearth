"""The blocks that belong to a numbered table caption ("Table 2: ...")."""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.table_headers import NUMBERED_CAPTION
from hearth.answers.passages.table_notes import table_note_indices

_TABLE_NUMBER = re.compile(r"\**Table\s+(\d+(?:\.\d+)?)\s*[.:]", re.I)

# A unit's blocks, and the smaller groups that stand in when it does not fit.
type Grouped = tuple[tuple[int, ...], tuple[tuple[int, ...], ...]]


def is_caption(block: Block) -> bool:
    source = block.source or block.text
    return block.kind == "prose" and bool(NUMBERED_CAPTION.match(source)) and len(source) <= 300


def flattened_table(text: str) -> bool:
    """A table whose layout was lost: a paragraph that is mostly numbers."""
    words = text.split()
    return len(words) >= 12 and 2 * sum(w[0].isdigit() for w in words) >= len(words)


def captioned_table(page: Sequence[Block], i: int, limit: int) -> Grouped | None:
    """The table at `i`: its caption and rows, or the paragraph above that points to it."""
    return _pointed(page, i, limit) or _captioned(page, i)


def _pointed(page: Sequence[Block], i: int, limit: int) -> Grouped | None:
    """A paragraph that says "see Table 2", directly above Table 2's caption, with that table."""
    j = i + 1
    if j == len(page) or page[j].path != page[i].path:
        return None
    number = _TABLE_NUMBER.match(page[j].text)
    if not number or not re.search(rf"\bTable\s+{re.escape(number[1])}(?!\.?\d)", page[i].text):
        return None
    table = _captioned(page, j)
    if not table or sum(len(page[k].text) + 2 for k in (i, *table[0])) > limit // 2:
        return None
    return (i, *table[0]), ((i,), table[0])


def _captioned(page: Sequence[Block], i: int) -> Grouped | None:
    """A numbered caption (maybe split for size) and the tables below it.

    A table printed as one run of numbers holds none of its caption's words, so it would
    lose to every block that does.
    """
    if not is_caption(page[i]) or (i and page[i - 1].source == page[i].source):
        return None
    j = i + 1
    while j < len(page) and page[j].source == page[i].source and page[j].path == page[i].path:
        j += 1
    end = j
    if end < len(page) and page[end].path == page[i].path and flattened_table(page[end].text):
        end += 1
    while end < len(page) and page[end].kind == "table":
        # A table can already carry this caption as display context for a row excerpt.
        path = tuple(
            h for h in page[end].path if not (h.caption and h.word_start == page[i].word_start)
        )
        if path != page[i].path:
            break
        end += 1
    if end == j:
        return None
    tables = tuple(range(j, end))
    group = (*range(i, j), *tables)
    if notes := table_note_indices(page, end - 1):
        return (*group, *notes), (group, tables)
    return group, (tables,)
