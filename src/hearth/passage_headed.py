"""A section whose heading is a word of the question keeps the text under that heading.

In a script written without spaces, the text of a section rarely repeats its heading's
word: bj.bendibao.com's "## 办理地点" (where to apply) answered "办理地点 地址 自助机" with
the two offices under it, which share no word with the question, and the reply showed the
heading alone (2026-11-30). In English the section's own sentences carry the question's
words, so this applies to question words written in such a script only.
"""

import re
from collections.abc import Sequence

from hearth.match_text import compatible
from hearth.passage_blocks import Block, Heading
from hearth.passage_spelling import substring_word
from hearth.search.words import script_words

_SECTION_CHARS = 1200
_SHARE = 0.5
_FEW = 2


def _asked(query: str) -> tuple[str, ...]:
    # "価格、在庫、送料" separates its words with a comma of the script, not a space.
    words = script_words(compatible(query).casefold())
    return tuple(dict.fromkeys(w for w in words if len(w) >= 2 and substring_word(w)))


_LINK = re.compile(r"\[[^\[\]\n]+\]\([^()\s]+\)")


def link_strip(text: str) -> bool:
    """A run of adjacent links with no description, sometimes after a short label."""
    return (
        text.count("](") >= 4 and len(_LINK.sub("", text).strip()) <= 15 and text.count(")[") >= 3
    )


def _opening(page: Sequence[Block], heading: Heading, room: int) -> tuple[int, ...]:
    """The blocks directly under the heading, in order, up to the section's share."""
    group: list[int] = []
    size = 0
    for i, block in enumerate(page):
        if not block.text or block.path[-1:] != (heading,):
            continue
        if group and link_strip(block.text) and not compatible(page[group[-1]].text).endswith(":"):
            # A strip below an answer can repeat the topic in every link. A heading
            # opening with links, or a list explicitly introduced here, still keeps them.
            break
        size += len(block.text) + 2
        if size > room:
            break
        group.append(i)
    return tuple(group)


def _rare(word: str, page: Sequence[Block]) -> bool:
    # A word on most of the page ("办理", to apply) names every section, so it names none.
    found = sum(word in compatible(block.text).casefold() for block in page if block.text)
    return found <= max(_FEW, len(page) // 4)


def headed_sections(page: tuple[Block, ...], query: str, limit: int) -> tuple[tuple[int, ...], ...]:
    """Groups to keep: the opening text of each section headed by a word of the question."""
    asked = tuple(w for w in _asked(query) if _rare(w, page))
    if not asked:
        return ()
    headings: dict[str, Heading] = {}
    for block in page:
        for heading in block.path:
            if heading.table or heading.caption:
                continue
            title = compatible(heading.title).casefold()
            for word in asked:
                if word in title:
                    headings.setdefault(word, heading)
    room = int(limit * _SHARE)
    groups: list[tuple[int, ...]] = []
    for heading in dict.fromkeys(headings.values()):
        group = _opening(page, heading, min(_SECTION_CHARS, room))
        if group:
            groups.append(group)
            room -= sum(len(page[i].text) + 2 for i in group)
    return tuple(groups)


def numbered_script_heading(page: tuple[Block, ...], terms: tuple[str, ...]) -> tuple[Block, ...]:
    """A surviving literal such as 令和8年 names one year's heading and its months."""
    if len(terms) != 1:
        return ()
    word = compatible(terms[0]).casefold()
    if not (substring_word(word) and any(c.isdecimal() for c in word)):
        return ()
    owners = {
        h
        for block in page
        for h in block.path
        if not h.table and not h.caption and compatible(h.title).casefold().startswith(word)
    }
    if len(owners) != 1:
        return ()
    owner = owners.pop()
    return tuple(block for block in page if owner in block.path)
