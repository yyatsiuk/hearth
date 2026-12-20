"""Continue a reply that holds only headings and label lines into the content after them."""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block, assemble, is_list_item, table_rows
from hearth.engine.content import token_count

# A modest continuation: the label's own answer is the first rows or paragraph below it.
FOLLOW_CHARS = 2000
_LABEL_WORDS = 6
_SENTENCE = re.compile(r"[.!?:;,\d]")


def is_label(block: Block) -> bool:
    """A heading with nothing under it, or a short line such as "Weekend Chart"."""
    text = block.text.strip()
    if not text:
        return True
    return (
        block.kind == "prose"
        and "\n" not in text
        and token_count(text) <= _LABEL_WORDS
        and not _SENTENCE.search(text)
        and not is_list_item(text)
    )


def only_labels(visible: Sequence[Block]) -> bool:
    return bool(visible) and all(is_label(b) for b in visible)


def _belongs(block: Block, last: Block) -> bool:
    """Whether the first content after the labels can be what they announce.

    Content of the same section does. Past the next heading only a table does, and only after a
    caption line ("Weekend Chart", then a heading over the chart's key): an author's name is not
    continued by the reviews, nor an empty section by the next one.
    """
    inside = block.path[: len(last.path)] == last.path
    return inside or (block.kind == "table" and bool(last.text.strip()))


def following(page: Sequence[Block], visible: tuple[Block, ...], limit: int) -> tuple[Block, ...]:
    """The content after a reply that shows only labels, up to FOLLOW_CHARS in all.

    "number one film weekend January 27-29 1995" names a date heading and the line "Weekend
    Chart"; the chart is the table below them, and it holds none of the words asked.
    """
    if not only_labels(visible):
        return visible
    last = visible[-1]
    room = min(limit, FOLLOW_CHARS)
    result = list(visible)
    section = None
    for block in page:
        if block.start <= visible[-1].start or not block.text:
            continue
        if section is not None and block.path != section:
            break  # the section the first content block stands in has ended
        if section is None and not _belongs(block, last):
            break
        if len(assemble((*result, block))[0]) <= room:
            result.append(block)
            section = block.path
            continue
        if block.kind == "table" and block.text.count("\n") >= 2:
            # A table too long for the room shows its first rows under its column headings.
            for row in table_rows(block):
                if len(assemble((*result, row))[0]) > room:
                    break
                result.append(row)
        break
    return tuple(result)
