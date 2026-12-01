"""Keep a Markdown definition term with the paragraphs under it."""

import re
from collections.abc import Iterator
from dataclasses import replace
from itertools import groupby

from hearth.passage_blocks import Block, Heading, is_list_item
from hearth.passage_literal import text_read

# The Markdown emitter writes <dt> as a standalone strong paragraph. Its first code
# span can name the field, with units or a type in parentheses after it.
_LABEL = re.compile(r"\*\*([^*\n]+)\*\*")
_FIELD = re.compile(r"`([^`]+)`(?:\s*\(|$)")


def _description(term: str, block: Block) -> bool:
    """A code field or a noun heading introducing prose, rather than a widget or value."""
    if block.kind != "prose" or is_list_item(block.text) or term.endswith(("?", "!", ".")):
        return False
    words = text_read(block.text).strip()
    return bool(_FIELD.match(term) or (len(words.split()) >= 4 and words.endswith((".", "!", "?"))))


def definitions(page: tuple[Block, ...]) -> Iterator[tuple[str, int, int]]:
    for _, group in groupby(enumerate(page), key=lambda pair: pair[1].path):
        label = title = ""
        start = end = 0
        for end, block in group:
            match = _LABEL.fullmatch(block.text.strip()) if block.kind == "prose" else None
            if match:
                if label and start + 1 < end and _description(title, page[start + 1]):
                    yield label, start, end
                title = text_read(match[1]).strip()
                code = _FIELD.match(title)
                label = code[1] if code else title
                start = end
        if label and start < end and _description(title, page[start + 1]):
            yield label, start, end + 1


def with_terms(page: tuple[Block, ...]) -> tuple[Block, ...]:
    result: list[Block] = []
    pos = 0
    for label, start, end in definitions(page):
        result.extend(page[pos:start])
        term = page[start]
        heading = Heading(
            -1 - term.start, 7, label, term.text, term.word_start, term.words, caption=True
        )
        result.extend(replace(b, path=(*b.path, heading)) for b in page[start + 1 : end])
        pos = end
    return (*result, *page[pos:])
