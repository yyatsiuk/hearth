"""What a news or blog page puts after its article: author box, tags, sharing, promotions.

A page that declares itself an article (Open Graph, schema.org) and names the container
of its text (`itemprop="articleBody"`, `post-content`, `article-body`...) has said where the
article ends. What follows that container inside the selected content is the site's, except
reader comments, notes and references, embedded documents and code, which are kept.

Measured on the 121 development pages of Scrapinghub's article benchmark (2026-11-19): 107
declare an article, 79 of those name a body container, and on 71 the named containers hold
most of the running text. None of the reference article text lies after the container;
what does is related stories, site footers, author boxes, newsletter and subscription
prompts, tags and share rows. Removing it raised precision on 41 pages and lowered recall
on none.

The container must hold the story: an empty or short container with the same name (an ad
slot called `post-body-1` in the middle of the text) says nothing about where the article
ends, so the named containers together must hold most of the page's running text.

Many pages name no container but have one `<article>` that holds the headline and the
story. An infinite-scroll template keeps an empty `<article>` after it, for the next story it
will append, so the page has two and the one with text is not picked alone; behind it come the
site's modules. On a regional news page (2026-12-19) the story held 88% of the running text and
the modules after it, with their review and listing lines, were half of what hearth returned.
That one article then stands for the named container, under the same conditions.
"""

from __future__ import annotations

import re

from hearth.engine.extract.article_body import declares_article, is_article_body
from hearth.engine.extract.story_lists import (
    _BODY_MIN,
    _may_contain_replies,
    _prose,
    _title,
)
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk

# Containers that can hold an article's text; a span or link named "post-text" is no body.
_BODY_TAGS = frozenset({"div", "section", "article", "main"})
# The named containers hold at least this share of the page's running text.
_BODY_SHARE = 2 / 3
# Notes, references and comments are the article's or its readers', wherever they sit. A
# paywall prompt says the text stops short: Substack's "Continue reading this post for free"
# sits in div.paywall after the post body (article-bytebytego-caching).
_NOTES = frozenset(
    {"references", "bibliography", "footnotes", "endnotes", "citations", "comments", "paywall"}
)
_NOTE_ROLES = frozenset(
    {"comment", "feed", "doc-bibliography", "doc-endnotes", "doc-footnote", "doc-endnote"}
)
_TECHNICAL = frozenset({"pre", "code", "math"})
_WORDS = re.compile(r"[\W_]+")


def _kept(node: Node, title: int | None) -> bool:
    """Text after the body that is still the article's or its readers'."""
    named = node.attrs.get("class", "") + " " + node.attrs.get("id", "")
    names = set(_WORDS.split(named.lower()))
    return bool(
        node.frame_url
        or node.tag in _TECHNICAL
        or id(node) == title
        or node.attrs.get("role", "").strip().lower() in _NOTE_ROLES
        or _NOTES & names
        or _may_contain_replies(node)
    )


def _bodies(node: Node, found: list[tuple[Node, ...]], path: tuple[Node, ...] = ()) -> None:
    """Paths to the outermost named body containers, outside comments and frames."""
    if node.frame_url or _may_contain_replies(node):
        return
    if node.tag in _BODY_TAGS and is_article_body(node):
        found.append((*path, node))
        return
    for child in node.children:
        _bodies(child, found, (*path, node))


def _replies(root: Node) -> frozenset[int]:
    """The outermost elements that may hold readers' replies."""
    found: list[int] = []
    pending = [root]
    while pending:
        node = pending.pop()
        if _may_contain_replies(node):
            found.append(id(node))
        else:
            pending.extend(node.children)
    return frozenset(found)


def _holds_story(root: Node, paths: list[tuple[Node, ...]]) -> bool:
    """Whether these containers hold most of the page's running text, and enough of it."""
    held = sum(_prose(path[-1]) for path in paths)
    # The whole page's prose is read only for containers that hold a story's worth.
    return held >= _BODY_MIN and held >= _prose(root, _replies(root)) * _BODY_SHARE


def _named_end(root: Node) -> tuple[Node, ...]:
    """The path to the last named body container, when those containers hold the story."""
    found: list[tuple[Node, ...]] = []
    _bodies(root, found)
    if not _holds_story(root, found):
        return ()
    return next(path for path in reversed(found) if _prose(path[-1]))


def _articles(node: Node, found: list[tuple[Node, ...]], path: tuple[Node, ...] = ()) -> None:
    """Paths to the outermost <article> elements with text, outside comments and frames."""
    if node.frame_url or _may_contain_replies(node):
        return
    if node.tag == "article" and text_content(node).strip():
        found.append((*path, node))
        return
    for child in node.children:
        _articles(child, found, (*path, node))


def _lone_article_end(root: Node, title: int | None) -> tuple[Node, ...]:
    """The path to the page's only article with text, when it holds the headline and the story."""
    found: list[tuple[Node, ...]] = []
    _articles(root, found)
    if title is None or len(found) != 1 or not _holds_story(root, found):
        return ()
    return found[0] if any(id(node) == title for node in walk(found[0][-1])) else ()


def _story_end(root: Node, title: int | None) -> tuple[Node, ...]:
    """Where the story ends: its named body container, else the page's one article."""
    return _named_end(root) or _lone_article_end(root, title)


def _after(node: Node, title: int | None) -> tuple[Node | None, int]:
    """A block after the body: kept, emptied of the site's parts, or removed."""
    if node.tag == "#text":
        return (node, 0) if not node.text.strip() else (None, 1)
    if _kept(node, title):
        return node, 0
    if not any(_kept(item, title) for item in walk(node)):
        return None, 1
    children: list[Node] = []
    removed = 0
    for child in node.children:
        kept, count = _after(child, title)
        removed += count
        if kept is not None:
            children.append(kept)
    return with_children(node, tuple(children)), removed


def _cut(node: Node, path: tuple[Node, ...], title: int | None) -> tuple[Node, int]:
    """``node`` is ``path[0]``: drop what follows ``path[1]``, level by level down to the body."""
    if len(path) == 1:
        return node, 0
    children: list[Node] = []
    removed = 0
    passed = False
    for child in node.children:
        if child is path[1]:
            kept, count = _cut(child, path[1:], title)
            children.append(kept)
            removed += count
            passed = True
        elif passed:
            after, count = _after(child, title)
            removed += count
            if after is not None:
                children.append(after)
        else:
            children.append(child)
    return with_children(node, tuple(children)), removed


def prune_article_tail(root: Node, snapshot: PageSnapshot) -> tuple[Node, int]:
    """Drop what follows a declared article's named body, keeping comments and notes."""
    if not declares_article(snapshot.root):
        return root, 0
    title = _title(root, snapshot)
    path = _story_end(root, title)
    if len(path) < 2:
        return root, 0
    return _cut(root, path, title)
