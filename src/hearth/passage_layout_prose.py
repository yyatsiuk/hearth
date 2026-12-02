"""Expose prose sections printed side by side in the single row of a layout table."""

import re
from collections.abc import Iterator

from hearth.engine.content import word_count
from hearth.passage_blocks import Block, Heading
from hearth.passage_table_headers import cells

_BREAK = re.compile(r"(?:<br\s*/?>\s*){2,}", re.I)
_HEADING = re.compile(r"(#{1,6})\s+(.+)")


def _pieces(block: Block) -> Iterator[Block]:
    if block.kind != "table" or "<br" not in block.text:
        yield block
        return
    rows = block.text.splitlines()
    if len(rows) != 2 or not re.fullmatch(r"[\s|:-]+", rows[1]):
        yield block
        return
    contents = cells(rows[0])
    if not all(not c or _HEADING.match(c) for c in contents) or not _BREAK.search(rows[0]):
        yield block
        return
    cursor = 0
    word = block.word_start
    for cell in contents:
        path = block.path
        for part in _BREAK.split(cell):
            if not (part := part.strip()):
                continue
            offset = block.text.index(part, cursor)
            word += word_count(block.text[cursor:offset].strip("| "))
            start = block.start + offset
            count = word_count(part)
            if m := _HEADING.fullmatch(part):
                # The inner title travels with its prose but has no outline selector.
                depth = len(m[1])
                path = tuple(h for h in path if h in block.path or h.level < depth)
                path += (Heading(-start - 1, depth, m[2], part, word, count, caption=True),)
            else:
                yield Block(part, "prose", start, word, count, path, source=part)
            cursor = offset + len(part)
            word += count


def layout_prose(page: tuple[Block, ...]) -> tuple[Block, ...]:
    return tuple(piece for block in page for piece in _pieces(block))
