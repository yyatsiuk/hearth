"""Reference and link sections of a page: where to read next, not the page's own text.

A question that names the page's subject matches every entry of "See also", "External links"
and a numbered reference list, and those entries filled the room left beside the passages with
the answer. They are read when the question asks for them, when an entry holds a word the text
lacks or matches more than any passage of it, and when nothing else matches.
"""

import re

from hearth.answers.passages.blocks import Block, Heading, is_list_item
from hearth.reply_memo import per_reply_by_identity

# Headings under which everything points elsewhere.
_POINTERS = frozenset(
    ("see also", "external links", "further reading", "related articles", "related news",
     "related stories", "related posts")
)  # fmt: skip
# Headings under which the list entries name sources. Prose there is ordinary text.
_SOURCE_LISTS = frozenset(
    ("references", "footnotes", "citations", "works cited", "notes and references",
     "references and notes")
)  # fmt: skip
# "Notes" and "Bibliography" can be a page's content: only an entry that links back to the
# sentence it supports is a footnote.
_MIXED = frozenset(("notes", "sources", "bibliography"))
_BACKLINK = re.compile(r"↑|\[\^|#cite[_-](?:ref|note)")
_HEADING_LINK = re.compile(r"\[[^\]]*\]\([^)]*\)")
_WORDS = re.compile(r"\w+")
_ASKED = re.compile(
    r"\b(?:see also|links?|urls?|references?|citations?|cited|sources|footnotes?|"
    r"further reading|bibliography|related)\b",
    re.I,
)


def _title(heading: Heading) -> str:
    # A wiki's "[edit]" link is not part of the section's name.
    return " ".join(_WORDS.findall(_HEADING_LINK.sub("", heading.title).casefold()))


def _points_away(block: Block) -> bool:
    titles = {_title(h) for h in block.path if not h.table and not h.caption}
    if titles & _POINTERS:
        return True
    if not is_list_item(block.text):
        return False
    return bool(titles & _SOURCE_LISTS or (titles & _MIXED and _BACKLINK.search(block.text)))


@per_reply_by_identity
def back_matter(page: tuple[Block, ...]) -> frozenset[int]:
    return frozenset(i for i, block in enumerate(page) if _points_away(block))


def asks_for_back_matter(query: str) -> bool:
    return bool(_ASKED.search(query))
