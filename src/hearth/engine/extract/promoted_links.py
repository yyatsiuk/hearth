"""Blocks of paid links an ad network adds below a story ("Partner news", "From around the web").

The network's click-through address carries the address of the page that showed the link, so
the network can credit the page: `https://clicks.example.net/go?id=7&ref=<this page, encoded>`.
An editorial link to another site never does. Networks also mark their links `rel="sponsored"`,
the attribute that says a link is paid for. A block whose links all leave the site that way,
and whose only other words are a short heading, is the network's and not the story's.

Seen on 2026-12-19 on a regional news page whose story ended in a "Partner news" heading and
four such links with the network's titles; every one carried both marks, and so did the
network's logo link beside the heading, which has no text and no page address.

Only text that follows a story is touched: the block must come after a paragraph's worth of
running text, so a sign-in page whose buttons carry the page address (`next=`) keeps them.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from hearth.engine.extract.story_lists import _BODY_MIN, _prose, _same_site
from hearth.engine.snapshot.dom import with_children
from hearth.engine.snapshot.page import Node, walk

# The network's heading is a few words ("Partner news"); a sentence beside the links is text.
_HEADING_WORDS = 8
_MIN_LINKS = 2
# Parts that are content in their own right: a block holding one is not a bare list of links.
_CONTENT = frozenset({"pre", "table", "figure", "details", "article", "form", "iframe"})


@dataclass(frozen=True, slots=True)
class _Tally:
    paid: int = 0
    other: int = 0
    words: int = 0

    def __add__(self, more: _Tally) -> _Tally:
        return _Tally(self.paid + more.paid, self.other + more.other, self.words + more.words)


def _paid(anchor: Node, page: str, host: str) -> bool:
    """Whether the link leaves the site marked as paid or with this page's address in it."""
    try:
        parts = urlsplit(anchor.attrs["href"])
        target = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"} or not target or _same_site(target, host):
        return False
    if "sponsored" in anchor.attrs.get("rel", "").lower().split():
        return True
    # Twice: a redirect can wrap an already encoded address.
    return page in unquote(unquote(f"{parts.path}?{parts.query}")).lower()


def _tally(node: Node, page: str, host: str, memo: dict[int, _Tally]) -> _Tally:
    if node.tag == "#text":
        return _Tally(words=len(node.text.split()))
    if node.tag == "a" and node.attrs.get("href"):
        tally = _Tally(paid=1) if _paid(node, page, host) else _Tally(other=1)
    elif node.frame_url or node.tag in _CONTENT:
        tally = _Tally(other=1)
    else:
        tally = _Tally(words=len(node.text.split()))
        for child in node.children:
            tally += _tally(child, page, host, memo)
    memo[id(node)] = tally
    return tally


def _paid_block(tally: _Tally) -> bool:
    return tally.paid >= _MIN_LINKS and not tally.other and tally.words <= _HEADING_WORDS


def _prune(
    node: Node, memo: dict[int, _Tally], seen: int, root: bool
) -> tuple[Node | None, int, int]:
    """The node without paid blocks after a story, the number removed and the prose passed."""
    tally = memo.get(id(node))
    if tally is None or tally.paid < _MIN_LINKS:
        return node, 0, _prose(node)
    # The page itself is never emptied: a page made only of such links is what it is.
    if not root and seen >= _BODY_MIN and _paid_block(tally):
        return None, 1, 0
    children: list[Node] = []
    removed = passed = 0
    for child in node.children:
        kept, count, prose = _prune(child, memo, seen + passed, False)
        removed += count
        passed += prose
        if kept is not None:
            children.append(kept)
    return with_children(node, tuple(children)), removed, passed


def _enough_paid(root: Node, page: str, host: str) -> bool:
    """Whether the page has as many paid links as a block needs before one can be dropped."""
    found = 0
    for node in walk(root):
        if node.tag == "a" and node.attrs.get("href") and _paid(node, page, host):
            found += 1
            if found >= _MIN_LINKS:
                return True
    return False


def prune_promoted_links(root: Node, page_url: str) -> tuple[Node, int]:
    """Drop blocks of paid links that follow the story's text; return the new tree and a count."""
    page = page_url.split("#", 1)[0].lower()
    host = urlsplit(page_url).hostname or ""
    if not page or not host or not _enough_paid(root, page, host):
        return root, 0
    memo: dict[int, _Tally] = {}
    _tally(root, page, host, memo)
    kept, removed, _ = _prune(root, memo, 0, True)
    return (kept or root), removed
