"""Keep a Markdown definition term with the paragraphs under it."""

import re
from collections.abc import Iterator
from dataclasses import replace
from itertools import groupby

from hearth.answers.passages.blocks import Block, Heading, is_list_item
from hearth.answers.passages.literal import text_read
from hearth.answers.passages.spelling import substring_word
from hearth.search.words import tokens

# The Markdown emitter writes <dt> as a standalone strong paragraph. Its first code
# span can name the field, with units or a type in parentheses after it.
_LABEL = re.compile(r"\*\*([^*\n]+)\*\*")
_FIELD = re.compile(r"`([^`]+)`(?:\s*\(|$)")


def _description(term: str, block: Block) -> bool:
    """A code field or a noun heading introducing prose, rather than a widget or value."""
    if block.kind != "prose" or is_list_item(block.text) or term.endswith(("?", "!", ".")):
        return False
    words = text_read(block.text).strip()
    if substring_word(term) and words.endswith(("\u3002", "\uff01", "\uff1f")):
        return True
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


def _names(query: str, label: str, term: Block) -> bool:
    name = label.casefold()
    if "](" in term.text:
        name = re.sub(r"\[([^\[\]]+)\]", r"\1", name)
    if name not in query or not tokens(name):
        return False
    # A short name inside a longer identifier or command option is another item.
    return bool(re.search(rf"(?<![\w./+#-]){re.escape(name)}(?!\w|[+#]|[./-]\w)", query))


def with_terms(page: tuple[Block, ...], query: str) -> tuple[Block, ...]:
    """Carry sibling labels when the question names an entry in that definition list."""
    result: list[Block] = []
    query = text_read(query).casefold()
    for _, group in groupby(definitions(page), key=lambda entry: page[entry[1]].path):
        entries = list(group)
        # Within an unspaced-script outline, an exact word in the explanation
        # can identify its entry even when the label phrases it differently.
        if not any(
            _names(query, label, page[start]) or (substring_word(query) and substring_word(label))
            for label, start, _ in entries
        ):
            continue
        if not result:
            result = list(page)
        for label, start, end in entries:
            term = page[start]
            heading = Heading(
                -1 - term.start, 7, label, term.text, term.word_start, term.words, caption=True
            )
            last_in_section = end == len(page) or page[end].path != term.path
            # With no following term, later ordinary paragraphs can be outside the glossary.
            # Carry the label only for pieces of its first paragraph when quoting excerpts.
            first_only = last_in_section and not _FIELD.match(term.text.strip()[2:-2])
            for i in range(start + 1, end):
                # An intervening table or list can begin a different topic under the same heading.
                b = page[i]
                if b.kind != "prose" or is_list_item(b.text):
                    break
                if first_only and i > start + 1 and not b.source_word:
                    break
                result[i] = replace(b, definition=heading)
    return tuple(result) if result else page
