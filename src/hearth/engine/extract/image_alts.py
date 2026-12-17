"""Image descriptions the reader already has in the text, or does not need.

Without `images=true` an image becomes one `[Image: alt]` line, so that a picture's
description is not lost. Five kinds of line only repeat or pad what the reader has, and are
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
4. The later photos of a numbered gallery: three or more small pictures close together whose
   descriptions differ only in a one- or two-digit number that counts up from 0 or 1 ("Ridge
   Tent 0", "Ridge Tent 1", ...). The first names the product (`numbered_photos`).
5. A linked picture whose link goes to the same address as a text link beside it that already
   holds the picture's words: the usual product card, a photo link and a title link
   (`twin_links.py`).

What stays: a linked picture whose link has no text of its own (the alt is the link's only
name; a linked image never loses its line for repeating nearby words, since the link is the
way to the picture), a picture in a `<figure>`, and a large picture standing in the text (a
chart, a diagram, a photo in an article, the numbered steps of a manual). Model numbers
("phone 16, 15, 14") and years are not photo numbers.

Measured on the 1,497 development pages of a public benchmark of saved pages, each rule alone
against the build before it (mean page F1, study and check parts): links with text +0.23 and
+0.23 points, list items and cards +0.06 and +0.04, long descriptions +0.17 and +0.25. Recall
fell by 0.01 to 0.02 points in all. Keeping the short alt of every linked picture as well lost
0.12 points. The words of a linked picture without text were found in the reference 47% of the
time (23% for a linked picture with text), which is why that one stays. Image lines were 86%
unwanted words before; dropping all of them would have gained 1.68 points and left an agent
without its charts and its linked tiles. Numbered galleries: +0.16 and +0.11 points, no recall
lost (17 pages changed; 1,226 of 5,720 image lines on the study part). Photo link beside a
title link: +0.19 and +0.08 more, recall -0.04 and -0.02 (collection pages -0.37; every word lost
is a second copy of a word the text link still holds).
"""

from __future__ import annotations

import re
from itertools import pairwise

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
# Rendered width and height from which an image is a figure; the size a diagram needs too.
FIGURE_MIN = (200.0, 100.0)
# A numbered gallery: one or two digits in a description (not a year), three photos or more
# within this many words of each other. The first stays and names the product.
_PHOTO_NUMBER = re.compile(r"(?<!\w)\d{1,2}(?!\w)")
_SERIES_MIN = 3
# A rating or a score counts up too, but it is not a photo: "Rated 3 out of 5 stars", "4/5".
_RATING = re.compile(
    r"\bout of\b|\d\s*/\s*\d|\bstars?\b|\brat(?:ed|ing|ings)\b|\bscor(?:e|es|ed)\b", re.I
)
_SERIES_GAP = 40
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


def _squash(text: str) -> str:
    """Letters and digits only, so that words glued or split in a title still compare equal."""
    return re.sub(r"[\W_]+", "", text.casefold())


def _photo_numbers(alt: str) -> list[tuple[tuple[str, str], int]]:
    """Each one- or two-digit number of a description, with the description around it."""
    if _RATING.search(alt):
        return []
    return [
        ((_squash(alt[: m.start()]), _squash(alt[m.end() :])), int(m[0]))
        for m in _PHOTO_NUMBER.finditer(alt)
    ]


def _small_photos(node: ContentNode, in_figure: bool, out: list[int | ContentNode]) -> None:
    """Words (as counts) and the small, shown, described pictures outside figures, in order."""
    if node.tag == "img":
        try:
            large = (
                float(node.attrs.get("rendered-width", "0")) >= FIGURE_MIN[0]
                and float(node.attrs.get("rendered-height", "0")) >= FIGURE_MIN[1]
            )
        except ValueError:
            return
        if _shown(node) and not large and not in_figure:
            out.append(node)
        return
    out.append(len(node.text.split()))
    for child in node.children:
        _small_photos(child, in_figure or node.tag == "figure", out)


def _is_gallery(numbers: list[int]) -> bool:
    """Photo numbers count up one by one from 0 or 1 (a repeat or a restart is allowed).

    Model numbers ("phone 16, 15, 14") and a rating's values (1, 3, 5) skip or run down.
    """
    return (
        len(set(numbers)) >= _SERIES_MIN
        and min(numbers) <= 1
        and all(b in {a, a + 1} or b <= 1 for a, b in pairwise(numbers))
    )


def numbered_photos(root: ContentNode) -> frozenset[int]:
    """Later small photos of a gallery whose descriptions differ from the first only in a number.

    One product's photos read "Ridge Tent 0", "Ridge Tent 1", "Ridge Tent 2": the first names
    the product, the rest repeat it. A series needs three photos close together, whose numbers
    count up from 0 or 1; model numbers ("phone 16", "phone 15", "phone 14"), years and the
    steps or figures of a manual (large pictures, or in a `<figure>`) are different pictures.
    """
    stream: list[int | ContentNode] = []
    _small_photos(root, False, stream)
    groups: dict[tuple[str, str], list[tuple[int, int, ContentNode]]] = {}
    words = 0
    for item in stream:
        if isinstance(item, int):
            words += item
            continue
        alt = item.attrs.get("alt", "")
        if len(alt.split()) >= _MIN_WORDS:
            for key, number in _photo_numbers(alt):
                groups.setdefault(key, []).append((words, number, item))
    dropped: set[int] = set()
    for members in groups.values():
        chain: list[tuple[int, int, ContentNode]] = []
        for member in (*members, None):
            if chain and (member is None or member[0] - chain[-1][0] > _SERIES_GAP):
                if _is_gallery([number for _, number, _ in chain]):
                    dropped.update(id(photo) for _, _, photo in chain[1:])
                chain = []
            if member is not None:
                chain.append(member)
    return frozenset(dropped)
