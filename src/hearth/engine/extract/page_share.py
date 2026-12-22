"""How much of a page's text a reading kept, counted the way a reader sees it.

`distill_low_confidence` compares the text a selection kept with the text the page shows. Both
sides count the text itself, without the blanks around it: a plain HTTP reading has no layout,
so every node has a box and the indentation a template engine writes between tags (a page read on
2026-12-19 had 37,000 characters of it against 13,000 of text) used to count as shown text, and
a complete short story under a big menu read as an unfinished selection.
"""

from __future__ import annotations

from hearth.engine.extract.story_lists import _BODY_MIN, prose_chars
from hearth.engine.snapshot.page import Node, walk

# A short story among menus and teaser lists is a small share of what the page shows. When a
# story's worth of running text was kept and what went is mostly link text (menus, lists of other
# stories), the low share only says the page has a lot of chrome: on regional news pages the
# stories were 19% and 13% of the visible characters, with all their text, and 91% and 83% of
# what was dropped was link text. A page whose dropped text is prose (a revision list beside an
# article that never loaded) keeps the warning.
_DROPPED_LINKS = 0.6


def shown_chars(node: Node, *, boxed: bool = False) -> int:
    """Characters of text under `node`, blanks around each piece left out.

    With `boxed`, only text that has a layout box: the page as it was drawn.
    """
    return sum(
        len(n.text.strip()) for n in walk(node) if n.text and (n.rect is not None or not boxed)
    )


def link_chars(node: Node) -> int:
    """Characters of text inside links, blanks around each piece left out."""
    if node.tag == "a":
        return shown_chars(node)
    return sum(link_chars(child) for child in node.children)


def story_kept(shown: Node, selected: Node) -> bool:
    """Whether the selection holds a story's worth of prose and what went is mostly link text."""
    if prose_chars(selected) < _BODY_MIN:
        return False
    dropped = shown_chars(shown) - shown_chars(selected)
    dropped_links = link_chars(shown) - link_chars(selected)
    return dropped > 0 and dropped_links >= dropped * _DROPPED_LINKS
