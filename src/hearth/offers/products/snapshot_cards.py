"""Result cards and embedded JSON taken from a rendered page's snapshot.

A card is the largest element that still links to exactly one product. Its visible text
pieces keep their order and boundaries, which the page's Markdown loses on some stores
(Target joins price, title and rating into one link text).
"""

import re
from collections.abc import Iterator

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.offers.products.contracts import Card

_SKIP = frozenset(("script", "style", "noscript", "svg", "template", "head"))
_STRUCK = frozenset(("del", "s", "strike"))
_MAX_CARDS = 120
_MAX_PIECES = 80
_MAX_PIECE = 300
_MAX_STATE = 3_000_000


def _hidden(node: Node) -> bool:
    return node.styles.get("display") == "none" or node.styles.get("visibility") == "hidden"


def _keys(node: Node, link: re.Pattern[str], memo: dict[int, frozenset[str]]) -> frozenset[str]:
    found: set[str] = set()
    if node.tag == "a" and (match := link.search(node.attrs.get("href", ""))):
        found.add(match[0])
    for child in node.children:
        found |= _keys(child, link, memo)
    memo[id(node)] = frozenset(found)
    return memo[id(node)]


def _pieces(node: Node, struck: bool = False) -> Iterator[str]:
    if node.tag in _SKIP or _hidden(node):
        return
    struck = struck or node.tag in _STRUCK
    if node.tag == "#text" and (text := " ".join(node.text.split())):
        yield f"~~{text[:_MAX_PIECE]}~~" if struck else text[:_MAX_PIECE]
    for child in node.children:
        yield from _pieces(child, struck)


def _labels(node: Node, link: re.Pattern[str]) -> tuple[str, ...]:
    """The product link's own names first, then image descriptions (Bing's full titles)."""
    links: list[str] = []
    images: list[str] = []
    for item in walk(node):
        if item.tag == "a" and link.search(item.attrs.get("href", "")):
            links.extend((item.attrs.get("aria-label", ""), " ".join(text_content(item).split())))
        elif item.tag == "img":
            images.append(item.attrs.get("alt", ""))
    found = (label[:_MAX_PIECE] for label in (*links, *images) if label.strip())
    return tuple(dict.fromkeys(found))


def _href(node: Node, key: str) -> str:
    for item in walk(node):
        href = item.attrs.get("href", "")
        if item.tag == "a" and key in href:
            return href
    return key


def cards(snapshot: PageSnapshot, link: re.Pattern[str]) -> tuple[Card, ...]:
    memo: dict[int, frozenset[str]] = {}
    _keys(snapshot.root, link, memo)
    found: list[Card] = []
    pending = [(snapshot.root, 0)]
    while pending and len(found) < _MAX_CARDS:
        node, parent = pending.pop()
        keys = memo[id(node)]
        if len(keys) == 1 and parent != 1:
            key = next(iter(keys))
            texts = tuple(_pieces(node))[:_MAX_PIECES]
            found.append(Card(href=_href(node, key), texts=texts, labels=_labels(node, link)))
            continue
        pending.extend((child, len(keys)) for child in reversed(node.children))
    return tuple(found)


def state(
    snapshot: PageSnapshot, ids: frozenset[str], prefixes: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """JSON-LD blocks, the named page-state scripts (Walmart's `__NEXT_DATA__`) and the
    scripts whose text starts with one of the prefixes (Best Buy's and Newegg's data)."""
    kept: list[str] = []
    for node in walk(snapshot.root):
        if node.tag != "script":
            continue
        named = node.attrs.get("type") == "application/ld+json" or node.attrs.get("id") in ids
        text = text_content(node) if named or prefixes else ""
        wanted = named or (prefixes and text.lstrip().startswith(prefixes))
        if wanted and len(text) <= _MAX_STATE:
            kept.append(text.lstrip())
    return tuple(kept)
