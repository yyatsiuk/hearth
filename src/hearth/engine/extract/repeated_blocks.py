"""Later exact copies of a block of text: a mobile copy of a desktop block, a card shown twice.

A block whose whole text appeared earlier on the page tells a reader nothing new. The later
copy is dropped when it is long enough not to be a label (a button, a badge, "Reply"; 8 words
and 5 gave the same score on the study pages, 12 gave less). A repeated line is kept where
it is data and not a copy:

* in code, tables, formulas, definition lists and headings (the same flag under two commands);
* a single line or a list under another heading than its first copy (the same ingredient line
  in two recipes, the same features of two plans), whereas a whole container that repeats is a
  copy wherever it sits;
* a line in two items of a list built alike whose other text differs (the same dates on two
  cards);
* inside a quote: its body is dropped only when it is a full copy of a post on the page, and
  "X said:" stays, so that a short quote still tells what the reply answers.

Measured on the WCXB development pages (study part, 2026-12-17): see the commit message.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from hearth.engine.extract.story_lists import _is_inline
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, subtree_stats, walk

# Blocks that can repeat. Inline elements are parts of a sentence; a link text that appears
# earlier does not make the paragraph around it a copy.
_BLOCKS = frozenset(
    {"p", "div", "section", "article", "aside", "li", "ul", "ol", "blockquote", "figcaption"}
)
# Repeated lines in these are data, not noise (a flag in two commands, a value in two rows).
_KEPT = frozenset({"pre", "code", "kbd", "samp", "table", "math", "dl", "form", "details"})
_HEADING = re.compile(r"h[1-6]")
_QUOTE = re.compile(r"quote|cite", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")
# Shorter than this is a label ("Add to cart", "Reply to this comment").
MIN_WORDS = 8


@dataclass(frozen=True, slots=True)
class _First:
    record: Node | None  # the item of a list this copy sat in, if any
    whole: bool  # the copy is all the text of its parent: a post body, not one paragraph of it
    section: int = 0


@dataclass(slots=True)
class _Seen:
    first: dict[str, _First] = field(default_factory=dict)
    section: int = 0


@dataclass(frozen=True, slots=True)
class _Where:
    record: Node | None = None  # the nearest enclosing item of a group of alike items
    quote: bool = False


def _normalized(node: Node) -> str:
    return " ".join(text_content(node).casefold().split())


def _text(node: Node) -> str | None:
    """The normalized text of a block that is long enough to be repeated content."""
    if subtree_stats(node).chars < MIN_WORDS * 2:
        return None
    text = _normalized(node)
    if len(text.split()) < MIN_WORDS:
        return None
    # Another destination or picture is another content, whatever the words say.
    targets = (item.attrs.get("href") or item.attrs.get("src") or "" for item in walk(node))
    return "\0".join((text, *(t for t in targets if t)))


def _kinds(node: Node) -> frozenset[str]:
    """The class words of an element, without the numbers sites append to them."""
    if not (classes := node.attrs.get("class", "")):
        return frozenset()
    return frozenset(w for w in (_DIGITS.sub("", c) for c in classes.split()) if w)


# Elements that are items of a list by their tag alone.
_ITEMS = frozenset({"article", "li"})


def _traits(node: Node) -> frozenset[str]:
    """What makes siblings alike: shared class words, or the tag of an item ("" stands for it)."""
    return _kinds(node) | (frozenset({""}) if node.tag in _ITEMS else frozenset())


def _grouped(children: tuple[Node, ...]) -> frozenset[int]:
    """The children that are items of a list: alike siblings, by tag or by a shared class word."""
    if len(children) < 2:
        return frozenset()
    counts = Counter((child.tag, trait) for child in children for trait in _traits(child))
    return frozenset(
        id(child)
        for child in children
        if any(counts[child.tag, trait] > 1 for trait in _traits(child))
    )


def _another_record(here: Node | None, first: Node | None) -> bool:
    """Copies in two different items of a list whose other text differs: a field of each item."""
    return (
        here is not None
        and first is not None
        and here is not first
        and _normalized(here) != _normalized(first)
    )


def _leaf(node: Node) -> bool:
    """A paragraph, a label, a line or a list, alone or in wrappers: what a heading can own."""
    if node.tag in {"ul", "ol"} or all(_is_inline(child) for child in node.children):
        return True
    parts = [child for child in node.children if subtree_stats(child).stripped > 0]
    return len(parts) == 1 and _leaf(parts[0])


def _is_copy(node: Node, key: str, seen: _Seen, where: _Where) -> bool:
    if key not in seen.first:
        return False
    first = seen.first[key]
    # One line or list under two headings is data (an ingredient, a plan's features). A whole
    # container that repeats is a copy wherever it sits (a mobile twin of a desktop block).
    if not where.quote and _leaf(node) and first.section != seen.section:
        return False
    # A quote repeats an earlier post on purpose; a short one tells what the reply answers.
    # Only the body of a full copy of a post is dropped (its "X said:" line is a label).
    if where.quote and not first.whole:
        return False
    if not where.quote and _another_record(where.record, first.record):
        return False
    return not any(item.tag in _KEPT for item in walk(node))


def _read(
    node: Node, seen: _Seen, where: _Where, in_group: bool = False, alone: bool = False
) -> tuple[Node | None, int]:
    if _HEADING.fullmatch(node.tag):
        seen.section += 1
        return node, 0
    if node.tag in _KEPT or node.frame_url:
        return node, 0
    key = _text(node) if node.tag in _BLOCKS else None
    if key is not None and _is_copy(node, key, seen, where):
        return None, 1
    inner = _Where(
        node if in_group else where.record,
        where.quote or node.tag == "blockquote" or bool(_QUOTE.search(node.attrs.get("class", ""))),
    )
    grouped = _grouped(node.children)
    children: list[Node] = []
    removed = 0
    texts = [subtree_stats(child).stripped > 0 for child in node.children]
    for index, child in enumerate(node.children):
        alone_child = sum(texts) == 1 and texts[index]
        kept, count = _read(child, seen, inner, id(child) in grouped, alone_child)
        removed += count
        if kept is not None:
            children.append(kept)
    if key is not None:
        seen.first.setdefault(key, _First(where.record, alone, seen.section))
    return with_children(node, tuple(children)), removed


def drop_repeated_blocks(root: Node) -> tuple[Node, int]:
    """Drop every block whose whole text already appeared earlier, and count them."""
    kept, removed = _read(root, _Seen(), _Where())
    return (kept or root), removed
