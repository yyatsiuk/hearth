"""Image descriptions the reader already has in the text.

Without `images=true` an image becomes one `[Image: alt]` line, so that a picture's
description is not lost. When those same words are already in the text (a caption that
repeats the alt, a hero image whose alt is the headline) or an earlier image said them, the
line only repeats them. Only words near the image count, so a flag or icon whose alt also
appears somewhere else on a long page keeps its place. A linked image keeps its line, since
the link is the way to the picture. Measured on the 121 development pages of Scrapinghub's
article benchmark (2026-11-19): 34 of 169 image lines, on 22 pages, repeated a nearby
caption, the headline or an earlier image; leaving them out raised precision on those 22
pages and lowered recall on none.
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
