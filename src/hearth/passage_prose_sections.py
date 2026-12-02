"""Recognize a prose paragraph that can supply context for an excerpt."""

import re

from hearth.passage_blocks import Block, is_list_item

_LINKS = re.compile(r"!?\[[^\]\n]*\](?:\([^()\n]*\)|\[[^\]\n]*\])?|https?://\S+")
_WORD = re.compile(r"[^\W\d_]+")


def ordinary_paragraph(block: Block) -> bool:
    if block.kind != "prose" or is_list_item(block.text) or block.words < 3:
        return False
    # A link label can look like a complete sentence. Require prose outside the links.
    prose = _LINKS.sub("", block.text).rstrip().rstrip("\"'\u2019\u201d)]*_")
    return prose.endswith((".", "?", "!")) and len(_WORD.findall(prose)) >= 3
