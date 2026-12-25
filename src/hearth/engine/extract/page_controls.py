"""Controls a page puts inside its main content: menus and small boxes the site names.

* A list of links that a site names as its menu and that is mostly links to other pages is
  navigation, even when it sits inside the main element. Tabs that switch panels, a table of
  contents, breadcrumbs and anything holding a heading or a paragraph are not.
* A small box (a few hundred characters) named as a signature, footer or share row is the
  site's. The names alone are unreliable for a large container (a class "footer"
  can wrap the page), but on the development pages a small box carrying one held unwanted
  text 88 to 95% of the time. A cart or account name did not hold: a product card's
  "cart" group is a button the reader wants named, so it is not in the list. Neither is a
  related or popular list: the functions related to one in a manual, or a school's popular
  courses, are what the page offers.
* A signature is a box of the site's only where its class says whose it is ("post-signature").
  Documentation tools give the same word, and "sig", to the names of functions and their
  parameters: removing those left descriptions that did not say what they describe.
* A name that the text writes as a method, `share(depth)`, is the entry's in a reference and says
  nothing about the box (article_body.site_names).
"""

from __future__ import annotations

import re

from hearth.engine.extract.article_body import site_names
from hearth.engine.extract.article_tail import _kept
from hearth.engine.extract.story_lists import _prose
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, subtree_stats, walk

_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_MENU_NAMES = frozenset(
    {"menu", "nav", "navbar", "navigation", "megamenu", "dropdown", "subnav", "topnav", "mainnav"}
)
# Lists of links that switch panels or point inside the page are not the site's menu.
_NOT_MENU = frozenset({"tab", "tabs", "tablist", "toc", "breadcrumb", "breadcrumbs", "pagination"})
_MENU_TAGS = frozenset({"div", "section", "aside", "ul", "ol", "span", "header"})
_BOX_TAGS = _MENU_TAGS | {"p", "li"}
# A restaurant's menu has prices; a site's has none.
_PRICE = re.compile(r"[$\u20ac\u00a3\u00a5]\s?\d|\d\s?(?:usd|eur|gbp)\b", re.I)
# A menu that is most of the page's text is an index page: its links are what it is for.
_MENU_SHARE = 1 / 2
# Link text over all text of a menu; prose with a few links in it is below this.
MENU_LINK_SHARE = 0.5
_MIN_MENU_LINKS = 2
# Words that name a box of the site's, and the most text such a box holds.
SMALL_BOXES: dict[str, int] = {
    "signature": 600,
    **dict.fromkeys(("footer", "colophon", "copyright"), 600),
    **dict.fromkeys(("newsletter", "subscribe", "share", "sharing", "follow", "social"), 100),
}
# What a signature is under, named in the same class: a post in a forum, a message in a list.
_SIGNED = frozenset({"post", "message", "mail", "email", "forum"})
# A footer of an article, a card or a dialog holds the part's own notes (a disclosure, a price).
_PART_NAMES = frozenset({"article", "entry", "post", "story", "card", "comment", "review", "modal"})
_FOOTERS = frozenset({"footer", "colophon", "copyright"})
# A box this large a share of the page's text is the page, whatever it is called.
_BOX_SHARE = 1 / 3


def _words(names: str) -> frozenset[str]:
    return frozenset(w.lower() for w in _WORDS.findall(names))


def _named(node: Node) -> str:
    return " ".join(node.attrs.get(k, "") for k in ("class", "id", "aria-label"))


def _names(node: Node) -> frozenset[str]:
    return _words(_named(node))


def _signs_a_message(node: Node) -> bool:
    """One class names both, as in "post-signature". The id does not count: in a reference it is
    the function's own name, and a function can be called "post"."""
    classes = (
        {w.lower() for w in _WORDS.findall(name)} for name in node.attrs.get("class", "").split()
    )
    return any("signature" in words and words & _SIGNED for words in classes)


def _real_links(node: Node) -> list[Node]:
    return [
        a
        for a in walk(node)
        if a.tag == "a"
        and (href := a.attrs.get("href", "").strip())
        and not href.startswith(("#", "javascript:", "mailto:", "tel:"))
    ]


def _has_prose(node: Node) -> bool:
    """A heading or a paragraph: a menu that holds them is a page of its own."""
    return any(item.tag in _HEADINGS for item in walk(node)) or _prose(node) > 0


def _is_menu(node: Node, parent: Node, total: int) -> bool:
    """A list of links a site calls its menu, inside the main text."""
    if node.tag not in _MENU_TAGS or node.attrs.get("role") in {"tablist", "tab"}:
        return False
    # The name rules out almost every element, so it comes before any look at what is inside.
    names = _names(node)
    if not names & _MENU_NAMES or names & _NOT_MENU:
        return False
    stats = subtree_stats(node)
    return (
        len(_real_links(node)) >= _MIN_MENU_LINKS
        and 0 < stats.stripped < total * _MENU_SHARE
        and stats.anchor_chars >= stats.stripped * MENU_LINK_SHARE
        and not _has_prose(node)
        and _PRICE.search(text_content(node)) is None
        # A menu beside running text in the same element is the author's example, not the site's.
        and _prose(parent, frozenset({id(node)})) == 0
        # The entry of a method called "menu", with its linked types.
        and bool(_words(site_names(node, _named(node))) & _MENU_NAMES)
    )


def _is_small_box(node: Node, total: int) -> bool:
    """A box that the site names as one of its own parts and that holds little text."""
    if node.tag not in _BOX_TAGS:
        return False
    names = _names(node)
    if names & _FOOTERS and names & _PART_NAMES:
        names -= _FOOTERS
    if "signature" in names and not _signs_a_message(node):
        names -= {"signature"}
    limit = max((SMALL_BOXES.get(name, 0) for name in names), default=0)
    size = subtree_stats(node).stripped if limit else 0
    return (
        0 < size <= limit
        and size < total * _BOX_SHARE
        # Comments, notes and code are kept wherever they sit (article_tail._kept).
        and not any(item.tag == "h1" or _kept(item, None) for item in walk(node))
        # The entry of a method called "share".
        and bool(_words(site_names(node, _named(node))) & names & SMALL_BOXES.keys())
    )


def _found(root: Node) -> frozenset[int]:
    """The outermost menus and small boxes: what is inside one goes with it."""
    total = subtree_stats(root).stripped
    found: set[int] = set()
    pending = [(root, root)]
    while pending:
        node, parent = pending.pop()
        if node is not root and (_is_menu(node, parent, total) or _is_small_box(node, total)):
            found.add(id(node))
        else:
            pending.extend((child, node) for child in node.children)
    return frozenset(found)


def _without(node: Node, drop: frozenset[int]) -> tuple[Node, int]:
    children: list[Node] = []
    removed = 0
    for child in node.children:
        if id(child) in drop:
            removed += 1
            continue
        kept, count = _without(child, drop)
        children.append(kept)
        removed += count
    return with_children(node, tuple(children)), removed


def prune_page_controls(root: Node) -> tuple[Node, int]:
    """Drop menus and small named boxes of the site, and count them."""
    drop = _found(root)
    return _without(root, drop) if drop else (root, 0)
