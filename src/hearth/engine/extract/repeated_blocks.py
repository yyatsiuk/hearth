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
  cards, the same summary of two operations), also when each item sits in a bare wrapper;
* the same line three or more times side by side (the warm-up of each workout in a plan); a
  whole container that many times is a slide cloned for a carousel;
* inside a quote: its body is dropped only when it is a full copy of a post on the page, and
  "X said:" stays, so that a short quote still tells what the reply answers.

Measured on the WCXB development pages (study part, 2026-12-17): see the commit message.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from hearth.engine.content import content_units
from hearth.engine.extract.story_lists import _is_inline
from hearth.engine.extract.text_leaf import bare_text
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
# A desktop line and its mobile copy make two. The same line this many times side by side is
# the page's own text (a drill, a form to print, a generated list) and is read as it stands.
SERIES = 3


@dataclass(frozen=True, slots=True)
class Repeats:
    """The page with its copies dropped, and what they were.

    A page is judged (blocked, empty, an error screen) by all it showed, so by its words and
    `dropped_words`. How much it says is its words without `series_words`, the equal neighbours
    read again and again: a template's placeholder text three times over is still placeholder.
    """

    root: Node
    blocks: int
    dropped_words: int
    series_words: int


@dataclass(frozen=True, slots=True)
class _First:
    record: Node | None  # the item of a list this copy sat in, if any
    whole: bool  # the copy is all the text of its parent: a post body, not one paragraph of it
    section: int = 0
    wrapped: Node | None = None  # the item it sat in, when the items stand in bare wrappers


@dataclass(slots=True)
class _Seen:
    first: dict[str, _First] = field(default_factory=dict)
    linked: dict[str, str] = field(default_factory=dict)  # a text: its first key with links
    section: int = 0
    dropped_words: int = 0
    series_words: int = 0


@dataclass(frozen=True, slots=True)
class _Where:
    record: Node | None = None  # the nearest enclosing item of a group of alike items
    quote: bool = False
    wrapped: Node | None = None  # the nearest enclosing bare wrapper of such an item


@dataclass(frozen=True, slots=True)
class _Place:
    """Where a block stands among its siblings."""

    grouped: bool = False  # an item of a group of alike siblings
    wrapped: bool = False  # a bare wrapper around such an item
    alone: bool = False  # all the text of its parent
    series: bool = False  # one of SERIES or more equal siblings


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
    targets = (
        item.attrs.get("href") or item.attrs.get("src") or "" for item in walk(node) if item.attrs
    )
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


def _wrapped(children: tuple[Node, ...]) -> frozenset[int]:
    """The bare wrappers (no class, one child) whose contents are alike: items of a list too."""
    held: dict[int, Node] = {}
    for child in children:
        inner = child
        while len(inner.children) == 1 and not _traits(inner):
            inner = inner.children[0]
        if inner is not child:
            held[id(child)] = inner
    alike = _grouped(tuple(held.values()))
    return frozenset(key for key, inner in held.items() if id(inner) in alike)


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


def _earlier(key: str, seen: _Seen) -> _First | None:
    """The first copy of a block: the same words with the same links, or with more of them.

    Jira repeats each comment as plain text that keeps its author's link and loses the links
    of the people it mentions. A copy without any link can be an article's own line under a
    teaser that leads to it, so it is no such copy.
    """
    if key in seen.first:
        return seen.first[key]
    text, *targets = key.split("\0")
    longer = seen.linked.get(text) if targets else None
    if longer is None or not set(targets) <= set(longer.split("\0")[1:]):
        return None
    return seen.first[longer]


def _remember(key: str, first: _First, seen: _Seen) -> None:
    seen.first.setdefault(key, first)
    text, _, targets = key.partition("\0")
    if targets:
        seen.linked.setdefault(text, key)


def _is_copy(node: Node, key: str, seen: _Seen, where: _Where) -> bool:
    first = _earlier(key, seen)
    if first is None:
        return False
    # One line or list under two headings is data (an ingredient, a plan's features). A whole
    # container that repeats is a copy wherever it sits (a mobile twin of a desktop block).
    if not where.quote and _leaf(node) and first.section != seen.section:
        return False
    # A quote repeats an earlier post on purpose; a short one tells what the reply answers.
    # Only the body of a full copy of a post is dropped (its "X said:" line is a label).
    if where.quote and not first.whole:
        return False
    if not where.quote and (
        _another_record(where.record, first.record) or _another_record(where.wrapped, first.wrapped)
    ):
        return False
    return not any(item.tag in _KEPT for item in walk(node))


def _first(seen: _Seen, where: _Where, place: _Place) -> _First:
    return _First(where.record, place.alone, seen.section, where.wrapped)


def _key(node: Node) -> str | None:
    """What a later copy of this block would share with it; None when it cannot be one."""
    return _text(node) if node.tag in _BLOCKS and not node.frame_url else None


def _read(
    node: Node, key: str | None, seen: _Seen, where: _Where, place: _Place
) -> tuple[Node | None, int]:
    if _HEADING.fullmatch(node.tag):
        seen.section += 1
        return node, 0
    if node.tag in _KEPT or node.frame_url:
        return node, 0
    if place.series and key in seen.first:
        seen.series_words += content_units(text_content(node))
        return node, 0
    if key is not None and not place.series and _is_copy(node, key, seen, where):
        seen.dropped_words += content_units(text_content(node))
        return None, 1
    if not node.children:  # a leaf holds no copies: it is only remembered
        if key is not None:
            _remember(key, _first(seen, where, place), seen)
        return node, 0
    inner = _Where(
        node if place.grouped else where.record,
        where.quote or node.tag == "blockquote" or bool(_QUOTE.search(node.attrs.get("class", ""))),
        node if place.wrapped else where.wrapped,
    )
    grouped, wrapped = _grouped(node.children), _wrapped(node.children)
    children: list[Node] = []
    removed = 0
    texts = [subtree_stats(child).stripped > 0 for child in node.children]
    keys = [_key(child) for child in node.children]
    times = Counter(own for own in keys if own is not None)
    for index, child in enumerate(node.children):
        if bare_text(child):  # never a block, so never a copy and never remembered
            children.append(child)
            continue
        own = keys[index]
        there = _Place(
            grouped=id(child) in grouped,
            wrapped=id(child) in wrapped,
            alone=sum(texts) == 1 and texts[index],
            series=own is not None and times[own] >= SERIES and _leaf(child),
        )
        kept, count = _read(child, own, seen, inner, there)
        removed += count
        if kept is not None:
            children.append(kept)
    if key is not None:
        _remember(key, _first(seen, where, place), seen)
    return with_children(node, tuple(children)), removed


def drop_repeated_blocks(root: Node) -> Repeats:
    """Drop every block whose whole text already appeared earlier, and count them."""
    seen = _Seen()
    kept, removed = _read(root, _key(root), seen, _Where(), _Place())
    return Repeats(kept or root, removed, seen.dropped_words, seen.series_words)
