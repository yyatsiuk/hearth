"""A business or place page's own facts, kept ahead of a focused reply's passages.

The reader writes a place page's facts first (engine/extract/place/facts.py). A question's
passages are chosen from the page after them, as for a product page's facts.
"""

import re

_START = "**Place** "
_END = re.compile(r"\*Place facts from this page's own structured data \([^)\n]+\)[^*\n]*\.\*")
_FACTS_CHARS = 8000


def place_facts(markdown: str) -> tuple[str, str] | None:
    """The reader's place facts at the start of a page and the page after them."""
    if not markdown.startswith(_START):
        return None
    end = _END.search(markdown, 0, _FACTS_CHARS)
    if end is None:
        return None
    return markdown[: end.end()], markdown[end.end() :].lstrip("\n")


def first_place(block: str) -> str:
    """The first place's lines and the closing line, for a reply too small for all of them."""
    places = block.split("\n\n")
    return f"{places[0]}\n\n{places[-1]}" if len(places) > 2 else block
