"""A picture link beside a text link to the same address.

A product card links its photo and its title to one page. The text link names the item and
gives the address, so the picture line (`[[Image: alt]](address)`) repeats both. The picture
keeps its line when the text link says nothing about the item ("Shop now", "Read more", a
price alone), since the picture is then the only name; when the two are far apart; and when
its description holds words the text link lacks (a role beside a name, a colour).
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from hearth.engine.content import ContentNode
from hearth.text.links import clean_url

_WORD = re.compile(r"\w+")
# Words that say what to do or what it costs, not what the item is.
_LABELS = frozenset(
    {
        "add",
        "buy",
        "cart",
        "click",
        "compare",
        "details",
        "from",
        "go",
        "here",
        "home",
        "info",
        "learn",
        "link",
        "more",
        "new",
        "now",
        "open",
        "options",
        "order",
        "quick",
        "read",
        "sale",
        "see",
        "select",
        "shop",
        "to",
        "view",
        "visit",
    }
)
# A text link this many words (of any kind) from the picture link, at most, belongs to its card.
_NEAR = 40
# The share of a description's words the text link must hold for the line to repeat it. Tolerates
# a gallery's photo number ("... Women's 0"); a description with words of its own stays.
_COVER = 0.8
# Words of this many letters are also looked for inside the glued text of a link ("MerrellMoab").
_GLUED = 4
# A link with this many words of its own already names its picture (image_alts.named_pictures).
_NAMED_MIN = 2


@dataclass(frozen=True)
class _Link:
    address: str
    start: int
    end: int
    own_words: int
    names: bool
    words: frozenset[str]
    pictures: tuple[ContentNode, ...]


@dataclass
class _Reading:
    base: str
    clean: Callable[[str, str], str | None]
    page: str  # `base` without its fragment
    words: int = 0
    links: list[_Link] = field(default_factory=list)


def _address(href: str, reading: _Reading) -> str | None:
    """The page a link goes to, without tracking parameters and fragment; None for no page."""
    url = reading.clean(href, reading.base)
    if url is None:
        return None
    parts = urlsplit(url)
    # The site's home and the page itself are navigation, not an item's page.
    if parts.scheme == "mailto" or (parts.path in {"", "/"} and not parts.query):
        return None
    address = parts._replace(fragment="").geturl()
    return None if address == reading.page else address


def _inside(
    node: ContentNode, in_figure: bool, texts: list[str], pictures: list[ContentNode]
) -> None:
    if node.tag == "img":
        if not in_figure:
            pictures.append(node)
        return
    texts.append(node.text)
    for child in node.children:
        _inside(child, in_figure or node.tag == "figure", texts, pictures)


def _walk(node: ContentNode, in_figure: bool, reading: _Reading) -> None:
    address = _address(node.attrs.get("href", ""), reading) if node.tag == "a" else None
    if address is None:
        reading.words += len(_WORD.findall(node.text))
        for child in node.children:
            _walk(child, in_figure or node.tag == "figure", reading)
        return
    texts: list[str] = []
    pictures: list[ContentNode] = []
    _inside(node, in_figure, texts, pictures)
    words = _WORD.findall(" ".join(texts).casefold())
    start = reading.words
    reading.words += len(words)
    names = any(w not in _LABELS and not w.isdigit() for w in words)
    reading.links.append(
        _Link(address, start, reading.words, len(words), names, frozenset(words), tuple(pictures))
    )


def _near_twins(
    owner: _Link, names: list[_Link], starts: list[int], ends: list[int]
) -> list[_Link]:
    """The naming links within _NEAR words of the owner; links are in reading order."""
    low = bisect_left(ends, owner.start - _NEAR)
    high = bisect_right(starts, owner.end + _NEAR)
    return [other for other in names[low:high] if other is not owner]


def twin_links(
    root: ContentNode, base: str, clean: Callable[[str, str], str | None] = clean_url
) -> frozenset[int]:
    """Pictures in a link whose address a text link nearby, with words of its own, shares."""
    reading = _Reading(base, clean, urlsplit(base)._replace(fragment="").geturl())
    _walk(root, False, reading)
    by_address: dict[str, list[_Link]] = {}
    for link in reading.links:
        by_address.setdefault(link.address, []).append(link)
    twinned: set[int] = set()
    for group in by_address.values():
        # In reading order, so starts and ends only grow: a window finds the neighbours.
        names = [link for link in group if link.names]
        starts, ends = [link.start for link in names], [link.end for link in names]
        for owner in group:
            if not owner.pictures or owner.own_words >= _NAMED_MIN:
                continue
            said = frozenset().union(
                *(other.words for other in _near_twins(owner, names, starts, ends))
            )
            for picture in owner.pictures:
                alt = _WORD.findall(picture.attrs.get("alt", "").casefold())
                held = sum(
                    w in said or (len(w) >= _GLUED and any(w in token for token in said))
                    for w in alt
                )
                if alt and held >= _COVER * len(alt):
                    twinned.add(id(picture))
    return frozenset(twinned)
