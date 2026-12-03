"""Lists of links to other pages of the site, set in a column beside the page's text.

A forum thread on teamblind.com (`forum-blind-sd-tips`, 2026-11-19) kept two such lists:
"Most Read" and "Hot in Software Engineering", each a heading over six cards, every card
one link to another thread (its channel, age, view count and title). They sit in a right
column, 600 of 2,540 pixels wide at x=1,892, beside the 1,282-pixel column that holds the
post and its comments. The chrome rules (`distill._boilerplate`) let them through: the
column carries no landmark, no class hint and no fixed position, and it is a little too
wide and too far left for the narrow-edge-column rule (under a quarter of the width,
starting past three quarters). Story lists (`story_lists.py`) only apply to articles.

The rule here is positional, relative to the page's own text rather than to the window:
the text column is the deepest element holding most (55%) of the page's text; a block
outside it whose box lies wholly to its left or right, and whose text is mostly links (over
60%, the chrome rule's density) to three or more other pages of the same site, named by
titles (four or more words a link on average), is a side list and goes. Nothing inside the
text column is touched, so a list in the text, a comment's links or a page of links that
is the content stays; nor are short labels beside it (crates.io's category tags beside a
crate, `code-crates-serde`) or links to other sites.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, subtree_stats, walk
from hearth.engine.urls import clean_url

# The share of the page's text a text column holds (distill's main-container share).
_COLUMN_SHARE = 0.55
# Link text over all text: the chrome rule's link density.
_DENSITY = 0.6
_MIN_LINKS = 3
# Words per link, on average, of a list of other pages' titles.
_HEADLINE_WORDS = 4
_CONTAINERS = frozenset({"div", "section", "aside", "ul", "ol", "nav"})


def _text(node: Node) -> int:
    return subtree_stats(node).stripped


def _column(root: Node) -> tuple[Node, ...]:
    """The path from `root` to the deepest element holding most of the page's text."""
    total = _text(root)
    path = [root]
    while total:
        inner = next((c for c in path[-1].children if _text(c) >= total * _COLUMN_SHARE), None)
        if inner is None or inner.tag == "#text":
            break
        path.append(inner)
    return tuple(path)


def _beside(box: Rect, column: Rect) -> bool:
    # Wholly left or right of the text column; a pixel of shared edge is still beside.
    return box.x >= column.x + column.width - 1 or box.x + box.width <= column.x + 1


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _side_list(node: Node, column: Rect, page: str, base: str) -> bool:
    box = node.rect
    if node.tag not in _CONTAINERS or box is None or box.width <= 0 or box.height <= 0:
        return False
    if not _beside(box, column):
        return False
    text = _text(node)
    anchors = [n for n in walk(node) if n.tag == "a" and n.attrs.get("href")]
    linked = sum(subtree_stats(a).stripped for a in anchors)
    targets = {
        url
        for a in anchors
        if (url := clean_url(a.attrs["href"], base)) and _host(url) == page and url != base
    }
    # Each link names another page, as a headline does; short labels ("Encoding", "No
    # standard library": crates.io's category tags beside a crate) are facts, not a list.
    words = sum(len(text_content(a).split()) for a in anchors)
    return (
        bool(text)
        and linked > text * _DENSITY
        and len(targets) >= _MIN_LINKS
        and words >= _HEADLINE_WORDS * len(anchors)
    )


def _prune(node: Node, path: tuple[Node, ...], box: Rect, page: str, base: str) -> tuple[Node, int]:
    """`node` without side lists; `path` leads to the text column, which is kept whole."""
    children: list[Node] = []
    removed = 0
    on_path = path[1] if len(path) > 1 and path[0] is node else None
    for child in node.children:
        if on_path is not None and child is on_path:
            if len(path) > 2:
                kept, count = _prune(child, path[1:], box, page, base)
                children.append(kept)
                removed += count
            else:
                children.append(child)
        elif _side_list(child, box, page, base):
            removed += 1
        else:
            kept, count = _prune(child, (), box, page, base)
            children.append(kept)
            removed += count
    return (with_children(node, tuple(children)) if removed else node), removed


def prune_side_lists(root: Node, snapshot: PageSnapshot, base: str) -> tuple[Node, int]:
    """`root` without link lists set beside its text column, and how many were removed."""
    path = _column(root)
    column = path[-1].rect
    if len(path) < 2 or column is None or column.width <= 0:
        return root, 0
    return _prune(root, path, column, _host(snapshot.final_url), base)
