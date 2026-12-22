"""Text a page holds in its document but does not show: noscript blocks and script-revealed text.

When a page shows almost nothing, its text may still be in the document. A forum's crawler view
sits in `<noscript>`; reveal-on-scroll prose waits at opacity 0; a streamed React segment waits
in a hidden holder until a script moves it. A site's script can fail, time out or be blocked, and
the reader would return an empty page although the publisher sent the text.

This module builds the snapshot of the page as if that text were shown, for the caller to read
with the ordinary distiller (menus, footers and chrome still go). The caller uses it only when
the page shows little compared with what the script would reveal (`enough`): hidden text beside
a visible article, or about as long as the visible page, stays out. It marks the result
`hidden_text`: text that is hidden on a page that shows little is also what a page plants for an
agent to read, so the warning travels with the text.

Never revealed: `display:none` menus, dialogs, templates and consent panels (a hidden holder of a
streamed segment is the one exception, and only when its placeholder shows where it belongs).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from hearth.engine.content import HIDDEN_STYLE, Block, ContentNode, content_units, plain
from hearth.engine.html import html_fragment
from hearth.engine.snapshot.dom import with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, walk

WARNING = "hidden_text"
SOURCE_META = "hidden_text_source"
FROM_NOSCRIPT = "noscript"
FROM_SCRIPT = "script"

# A page with at most FEW_WORDS shows almost nothing: the hidden reading must have at least
# MIN_WORDS and GROWTH times as many words (the 26 empty pages of the study set had 0 to 9).
FEW_WORDS = 20
MIN_WORDS = 60
GROWTH = 5
# A page that shows more (a menu, a banner, a heading) is replaced only by a reading with
# SOME_GROWTH times its words, and the words it adds must be paragraphs (at least MIN_WORDS of
# them, and a third of all added). The articles that wait at opacity 0 for a scroll script had
# 8 to 3,000 times the visible words; a mega-menu is short lines; a planted instruction is about
# as long as the page it sits on.
SOME_GROWTH = 8
PROSE_SHARE = 3
# A block of this many words or more, with no block inside it, is a paragraph and not a label.
PROSE_BLOCK = 15
# A noscript block with less text is a notice ("Please enable JavaScript"), a tracking pixel
# or a stylesheet link, not a page.
NOSCRIPT_WORDS = 30
# The raw HTML of one noscript block read as markup; a larger one is not parsed.
MAX_MARKUP = 2_000_000

# A box that leaves the geometry rules neutral, as in a plain HTTP read (http_first/extract.py).
_BOX = Rect(0.0, 200.0, 1280.0, 400.0)
_IMAGE = Rect(0.0, 200.0, 100.0, 100.0)
_STREAM_HOLDER = re.compile(r"S:([0-9a-z]+)")
_STREAM_PLACE = re.compile(r"B:([0-9a-z]+)")
_INERT = frozenset({"head", "script", "style", "template"})


@dataclass(frozen=True, slots=True)
class HiddenReading:
    """The page as if its hidden text were shown, and where that text was."""

    snapshot: PageSnapshot
    source: str
    # The words this reading shows that the page did not (an upper bound: nested text twice).
    words: int


def readings(snapshot: PageSnapshot) -> Iterator[HiddenReading]:
    """The ways to show hidden text, publisher's noscript first; each only if it finds some."""
    if (shown := _with_noscript(snapshot)) is not None:
        yield HiddenReading(shown[0], FROM_NOSCRIPT, shown[1])
    if (revealed := _with_revealed(snapshot)) is not None:
        yield HiddenReading(revealed[0], FROM_SCRIPT, revealed[1])


def reveals_enough(few: int, shown: int) -> bool:
    """Whether a reading that shows `shown` more words could pass `enough`, before it is read."""
    if few <= FEW_WORDS:
        return True
    # What the page shows plus what the reading adds is at most what the reading has.
    return few + shown >= max(MIN_WORDS, SOME_GROWTH * few)


def enough(few: int, more: int, prose: int) -> bool:
    """Whether a reading with `more` words, `prose` of them new paragraphs, is the page's text.

    A page that shows almost nothing needs `more` to be many times `few`. One that shows more
    needs it to be many more times, and what it adds to be paragraphs and not lists of labels.
    """
    if few <= FEW_WORDS:
        return more >= max(MIN_WORDS, GROWTH * few)
    added = max(MIN_WORDS, (more - few) // PROSE_SHARE)
    return more >= max(MIN_WORDS, SOME_GROWTH * few) and prose >= added


def prose_units(root: ContentNode) -> int:
    """The words in paragraphs: blocks of PROSE_BLOCK words or more with no block inside."""
    total = 0
    pending = [root]
    while pending:
        node = pending.pop()
        inner = [child for child in node.children if isinstance(child, Block)]
        pending.extend(node.children)
        if isinstance(node, Block) and not inner:
            words = content_units(plain(node))
            total += words if words >= PROSE_BLOCK else 0
    return total


def _units(node: Node) -> int:
    pending = [node]
    words = 0
    while pending:
        item = pending.pop()
        if item.tag in _INERT:
            continue
        if item.text:
            words += content_units(item.text)
        pending.extend(item.children)
    return words


# --- noscript ---------------------------------------------------------------------------------


def _with_noscript(snapshot: PageSnapshot) -> tuple[PageSnapshot, int] | None:
    if all(node.tag != "noscript" for node in walk(snapshot.root)):
        return None
    root, words = _unwrap(snapshot.root, rendered=True)
    return (replace(snapshot, root=root), words) if words else None


def _unwrap(node: Node, *, rendered: bool) -> tuple[Node, int]:
    """The tree with each substantial noscript block shown as a div, and the words shown."""
    if node.tag in _INERT or (not node.children and node.tag != "noscript"):
        return node, 0
    if node.tag == "noscript":
        shown = _shown(node) if rendered else None
        return (shown, _units(shown)) if shown is not None else (node, 0)
    below = rendered and node.rect is not None
    children: list[Node] = []
    words = 0
    for child in node.children:
        kept, found = _unwrap(child, rendered=below)
        children.append(kept)
        words += found
    return (with_children(node, tuple(children)), words) if words else (node, 0)


def _shown(noscript: Node) -> Node | None:
    """A noscript block as the div it would be with scripts off, if it has enough text."""
    if noscript.rect is not None:
        # Scripts were off when the page was read: Chrome laid the block out as it is.
        content = noscript
    else:
        children = noscript.children
        if children and all(child.tag == "#text" for child in children):
            # Scripts were on: the block is one text node of raw HTML (a plain read parses
            # it into elements without boxes, which `_laid_out` gives).
            markup = "".join(child.text for child in children)
            if len(markup) > MAX_MARKUP:
                return None
            parsed = tuple(_converted(node) for node in html_fragment(markup))
            content = replace(noscript, children=parsed)
        else:
            content = noscript
        content = _laid_out(content)
    if _units(content) < NOSCRIPT_WORDS:
        return None
    return replace(content, tag="div", attrs={}, styles={})


def _converted(node: ContentNode) -> Node:
    attrs = dict(node.attrs)
    styles = {"display": "none"} if _marked_hidden(attrs) else {}
    return Node(
        node.tag,
        attrs,
        node.text,
        styles=styles,
        children=tuple(_converted(child) for child in node.children),
    )


def _marked_hidden(attrs: dict[str, str]) -> bool:
    return "hidden" in attrs or bool(HIDDEN_STYLE.search(attrs.get("style", "")))


def _laid_out(node: Node) -> Node:
    """The subtree with a box on every node that is not itself hidden."""
    if node.styles.get("display") == "none":
        return node
    box = _IMAGE if node.tag == "img" else _BOX
    return replace(node, rect=box, children=tuple(_laid_out(child) for child in node.children))


# --- text a script would show -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Stream:
    """The streamed segments of a page: holders by number, and the numbers with a placeholder."""

    holders: dict[str, Node]
    places: frozenset[str]


def _with_revealed(snapshot: PageSnapshot) -> tuple[PageSnapshot, int] | None:
    stream = _stream(snapshot.root)
    # Words come only from a streamed holder or a node a script hid; most pages have neither.
    if not stream.holders and not any(map(_script_hidden, walk(snapshot.root))):
        return None
    root, words = _revealed(snapshot.root, stream)
    return (replace(snapshot, root=root), words) if words else None


def _stream(root: Node) -> _Stream:
    """React streams a suspended part as `<template id="B:n">` where it belongs and, later,
    `<div hidden id="S:n">` with its content; a script moves one into the other."""
    holders: dict[str, Node] = {}
    places: set[str] = set()
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag == "template" and (place := _STREAM_PLACE.fullmatch(node.attrs.get("id", ""))):
            places.add(place[1])
        elif node.tag == "div" and "hidden" in node.attrs and node.rect is None:
            held = _STREAM_HOLDER.fullmatch(node.attrs.get("id", ""))
            if held and node.children:
                holders.setdefault(held[1], node)
        if node.tag not in _INERT:
            pending.extend(node.children)
    return _Stream(holders, frozenset(places))


def _revealed(node: Node, stream: _Stream) -> tuple[Node, int]:
    """The tree with script-hidden text shown, and the words that were hidden."""
    # A leaf with no attribute is no streamed segment: only a script could have hidden it.
    if node.tag in {"script", "style", "head"} or not (
        node.children or node.attrs or _script_hidden(node)
    ):
        return node, 0
    if segment := _segment(node, stream):
        return segment
    words = 0
    styles = node.styles
    if _script_hidden(node):
        styles = {k: v for k, v in node.styles.items() if k not in {"opacity", "visibility"}}
        # At least one, so that a hidden punctuation mark is shown too (a colon after a label).
        words = max(_units(node), 1)
    children: list[Node] = []
    for child in node.children:
        kept, found = _revealed(child, stream)
        children.append(kept)
        words += found
    if not words:
        return node, 0
    return replace(node, styles=styles, children=tuple(children)), words


def _segment(node: Node, stream: _Stream) -> tuple[Node, int] | None:
    """A streamed segment's placeholder becomes its content; the holder is emptied."""
    if node.tag == "template" and (place := _STREAM_PLACE.fullmatch(node.attrs.get("id", ""))):
        holder = stream.holders.get(place[1])
        if holder is None:
            return node, 0
        # A holder inside another is placed by the segment that contains its placeholder.
        shown, found = _revealed(_shown_holder(holder), stream)
        return shown, _units(holder) + found
    held = _STREAM_HOLDER.fullmatch(node.attrs.get("id", "")) if node.tag == "div" else None
    if not (held and "hidden" in node.attrs and node.rect is None and held[1] in stream.holders):
        return None
    if held[1] in stream.places:
        # Its content moved to the placeholder, which counted it.
        return replace(node, children=()), 0
    shown, found = _revealed(_shown_holder(node), stream)
    return shown, _units(node) + found


def _shown_holder(holder: Node) -> Node:
    return _laid_out(replace(holder, tag="div", attrs={}, styles={}))


def _script_hidden(node: Node) -> bool:
    """Hidden by what a script would undo: faded out and never faded in, or visibility hidden."""
    styles = node.styles
    return node.rect is not None and (
        styles.get("visibility") in {"hidden", "collapse"}
        or (styles.get("opacity") == "0" and not node.was_visible)
    )
