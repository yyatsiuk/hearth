"""Image descriptions the reader already has in the text, or does not need.

Without `images=true` an image becomes one `[Image: alt]` line, so that a picture's
description is not lost. Three kinds of line only repeat or pad what the reader has, and are
left out:

1. A line whose words are already in the text (a caption that repeats the alt, a hero image
   whose alt is the headline) or that an earlier image said. Only words near the image count,
   so a flag or icon whose alt also appears somewhere else on a long page keeps its place.
   Measured on the 121 development pages of Scrapinghub's article benchmark (2026-11-19): 34
   of 169 image lines, on 22 pages, repeated a nearby caption, the headline or an earlier
   image; leaving them out raised precision on those 22 pages and lowered recall on none.
2. A picture inside a link, list item or card that has text of its own (two words or more
   besides the picture): that text names the item, and the alt of a product photo or a story
   thumbnail is the same name or a description of the photo (`named_pictures`).
3. A long description (12 words or more) of an unlinked picture that is not in a figure and
   not large (`long_descriptions`): photo descriptions of a paragraph, written for search
   engines, which an agent cannot use to answer anything the text does not.

What stays: a linked picture whose link has no text of its own (the alt is the link's only
name; a linked image never loses its line for repeating nearby words, since the link is the
way to the picture), a picture in a `<figure>`, and a large picture standing in the text (a
chart, a diagram, a photo in an article).

Measured on the 1,497 development pages of a public benchmark of saved pages, each rule alone
against the build before it (mean page F1, study and check parts): links with text +0.23 and
+0.23 points, list items and cards +0.06 and +0.04, long descriptions +0.17 and +0.25. Recall
fell by 0.01 to 0.02 points in all. Keeping the short alt of every linked picture as well lost
0.12 points. The words of a linked picture without text were found in the reference 47% of the
time (23% for a linked picture with text), which is why that one stays. Image lines were 86%
unwanted words before; dropping all of them would have gained 1.68 points and left an agent
without its charts and its linked tiles.
"""

from __future__ import annotations

import re

from hearth.engine.content import ContentNode

_WORD = re.compile(r"\w+")
# Shorter descriptions ("Logo", "Chart") are labels; they are only shown for figure-sized
# images, where the line says a picture is there.
_MIN_WORDS = 3
# The caption, the headline beside a lead photo: words within this many of the image.
_NEAR = 150
# A link, list item or card names its picture with this many words of its own. A list item
# or article with more text than _ITEM_MAX is a post, not a card: its photo is content.
# (60 against 200 words: 0.02 points more, and photos in long posts.)
_NAMED_MIN = 2
# Alt text of this many words is a paragraph, not a name (12 and over: 5,264 words, 10% wanted).
_LONG = 12
_ITEM_MAX = 60
_LINK_MAX = 10_000
_ITEM_TAGS = frozenset({"li", "article"})
_CARD = re.compile(
    r"(?:^|[\s_-])(?:card|tile|teaser|item|product|result|post|entry)(?:$|[\s_-])", re.I
)


def _words(text: str) -> str:
    return " ".join(_WORD.findall(text.casefold()))


def _shown(node: ContentNode) -> bool:
    try:
        width = float(node.attrs.get("rendered-width", "0"))
        height = float(node.attrs.get("rendered-height", "0"))
    except ValueError:
        return False
    return width > 1 and height > 1


def _stream(node: ContentNode, out: list[str | ContentNode]) -> None:
    """Words in reading order, with each image at its place."""
    if node.tag == "img":
        out.append(node)
    out.extend(_WORD.findall(node.text.casefold()))
    for child in node.children:
        _stream(child, out)


def repeated_descriptions(root: ContentNode) -> frozenset[int]:
    """Images whose alt text is in the nearby text, or was said by an earlier image."""
    stream: list[str | ContentNode] = []
    _stream(root, stream)
    said: set[str] = set()
    repeated: set[int] = set()
    for index, item in enumerate(stream):
        if isinstance(item, str) or not _shown(item):
            continue
        alt = _words(item.attrs.get("alt", ""))
        if len(alt.split()) < _MIN_WORDS:
            continue
        before = [w for w in stream[max(0, index - _NEAR) : index] if isinstance(w, str)]
        after = [w for w in stream[index + 1 : index + 1 + _NEAR] if isinstance(w, str)]
        near = f" {' '.join(before)} | {' '.join(after)} "
        if alt in said or f" {alt} " in near:
            repeated.add(id(item))
        said.add(alt)
    return frozenset(repeated)


def _item(node: ContentNode) -> bool:
    return node.tag in _ITEM_TAGS or _CARD.search(node.attrs.get("class", "")) is not None


def _text_words(node: ContentNode, seen: dict[int, int]) -> int:
    """Words of text under the node; a picture has none, its alt text is an attribute."""
    if id(node) not in seen:
        seen[id(node)] = len(_WORD.findall(node.text)) + sum(
            _text_words(child, seen) for child in node.children
        )
    return seen[id(node)]


def named_pictures(root: ContentNode) -> frozenset[int]:
    """Images inside a link, list item or card whose own text already names the item.

    A product card, a story in a list or a linked tile writes its title and details as text
    next to the picture; the picture's description then repeats or pads them. Figures keep
    their line, a linked picture whose link has no text of its own keeps its line as the
    link's only name, and a large picture in the running text is not inside an item.
    """
    seen: dict[int, int] = {}
    named: set[int] = set()
    # node, nearest link, nearest list item or card, inside a figure
    stack: list[tuple[ContentNode, ContentNode | None, ContentNode | None, bool]] = [
        (root, None, None, False)
    ]
    while stack:
        node, link, item, in_figure = stack.pop()
        if node.tag == "img":
            if in_figure:
                continue
            owner = link if link is not None else item
            if owner is not None and _NAMED_MIN <= _text_words(owner, seen) <= (
                _ITEM_MAX if link is None else _LINK_MAX
            ):
                named.add(id(node))
            continue
        below = (
            node if node.tag == "a" else link,
            node if _item(node) else item,
            in_figure or node.tag == "figure",
        )
        stack.extend((child, *below) for child in node.children)
    return frozenset(named)


def long_descriptions(root: ContentNode) -> frozenset[int]:
    """Unlinked images outside any figure whose alt text runs to a paragraph."""
    found: set[int] = set()
    stack: list[tuple[ContentNode, bool]] = [(root, False)]
    while stack:
        node, covered = stack.pop()
        if node.tag == "img":
            if not covered and len(node.attrs.get("alt", "").split()) >= _LONG:
                found.add(id(node))
            continue
        covered = covered or node.tag in {"figure", "a"}
        stack.extend((child, covered) for child in node.children)
    return frozenset(found)


def image_links(root: ContentNode) -> tuple[set[int], set[int]]:
    """Identify linked pictures and those whose link belongs to a captioned figure."""
    linked: set[int] = set()
    figures: set[int] = set()
    stack: list[tuple[ContentNode, str | None, bool]] = [(root, None, False)]
    while stack:
        node, href, in_figure = stack.pop()
        if node.tag == "a":
            href = node.attrs.get("href", "")
        if node.tag == "img" and href is not None:
            linked.add(id(node))
            if node.attrs.get("title") and (in_figure or (href and href == node.attrs.get("src"))):
                figures.add(id(node))
        else:
            stack.extend((c, href, in_figure or node.tag == "figure") for c in node.children)
    return linked, figures
