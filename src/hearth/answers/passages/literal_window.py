"""A line too long for the room, cut around the one place the question names, not at its start.

A minified script can be one 100,000-character line with a setting 100,000 characters in. The
question named that setting; the reply showed the first 8,000 characters, none of them the
answer, and pointed back to offset zero. When the question names something written exactly,
and it appears once on the page, the reply shows that place.
"""

import re
import unicodedata
from dataclasses import replace
from itertools import islice

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.literal import QUOTED, asked_terms, asked_words, distinctive
from hearth.engine.content import word_count

# A name written as code: camelCase, snake_case, a dotted path or a flag. An ordinary word
# recurs on a page, so finding one says nothing about where the answer is.
_CODE_NAME = re.compile(r"[a-z][A-Z]|[^\W_]_+[^\W_]|[^\W_]\.[^\W_]|^--")
# The address of a Markdown link or image. A window could end inside it.
_LINK_ADDRESS = re.compile(r"\]\((?:https?:|mailto:|[/#]|\.{1,2}/)")
_JOINER = "‍"
_SKIN_TONES = ("\U0001f3fb", "\U0001f3ff")  # the first and last emoji modifier


def literal_terms(query: str) -> tuple[str, ...]:
    """The names a question writes exactly: quoted text, codes and ids, words written as code."""
    quoted = {(m[1] or m[2]).strip() for m in QUOTED.finditer(query)}
    code = (w for w in asked_words(QUOTED.sub(" ", query)) if _CODE_NAME.search(w))
    words = (*asked_terms(query).terms, *code)
    named = (t for t in words if t in quoted or distinctive(t) or _CODE_NAME.search(t))
    return tuple(dict.fromkeys(t for t in named if t))


def _identifier_char(char: str) -> bool:
    return char.isalnum() or char in "_$"


def _whole_word_starts(page: str, term: str) -> list[int]:
    """Where `term` stands on the page as a whole name: `advanceBookingDaysMax` is another."""
    left = r"(?<![\w$])" if _identifier_char(term[0]) else ""
    right = r"(?![\w$])" if _identifier_char(term[-1]) else ""
    matches = re.finditer(left + re.escape(term) + right, page)
    return [m.start() for m in islice(matches, 2)]  # Two matches already rule out a window.


def _places(page: str, terms: tuple[str, ...]) -> list[tuple[int, int]] | None:
    """The one place each named term stands, or None when any of them stands in two."""
    places: list[tuple[int, int]] = []
    for term in terms:
        starts = _whole_word_starts(page, term)
        if len(starts) > 1:
            return None
        places.extend((at, at + len(term)) for at in starts)
    return places


def _inside_a_character(text: str, at: int) -> bool:
    """Whether a cut before `text[at]` parts a letter from its marks or an emoji from its joins."""
    if not 0 < at < len(text):
        return False
    char = text[at]
    return (
        unicodedata.category(char)[0] == "M"
        or _JOINER in (char, text[at - 1])
        or _SKIN_TONES[0] <= char <= _SKIN_TONES[1]
    )


def _window(text: str, first: int, last: int, room: int) -> tuple[int, int]:
    """The `room` characters centred on `text[first:last]`, with no edge inside a character."""
    start = max(0, (first + last) // 2 - room // 2)
    end = min(len(text), start + room)
    while start < first and _inside_a_character(text, start):
        start += 1
    while end > last and _inside_a_character(text, end):
        end -= 1
    return start, end


def around_name(block: Block, page: str, query: str, room: int, shown: int) -> Block | None:
    """`block` cut to `room` characters around the one place `query` names in it.

    None when the block should keep its start: it is not one line of the page's own text, it
    carries a link address, the question names nothing exactly, a name stands twice, the names
    are further apart than the room, or all of them are already in the first `shown`
    characters.
    """
    text = block.text
    if (
        room <= 0
        or len(text.splitlines()) != 1
        or page[block.start : block.start + len(text)] != text
        or _LINK_ADDRESS.search(text)
        or not (terms := literal_terms(query))
        or not (places := _places(page, terms))
    ):
        return None
    first = min(begin for begin, _ in places) - block.start
    last = max(end for _, end in places) - block.start
    if first < 0 or last > len(text) or last - first > room or last <= shown:
        return None
    start, end = _window(text, first, last, room)
    window = text[start:end]
    words = word_count(text[:start])
    return replace(
        block,
        text=window,
        source=window,
        words=word_count(window),
        linked_text="",
        start=block.start + start,
        word_start=block.word_start + words,
        source_word=block.source_word + words,
    )
