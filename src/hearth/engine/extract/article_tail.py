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
"""

from __future__ import annotations

import re

from hearth.engine.extract.article_body import is_article_body
from hearth.engine.extract.story_lists import (
    _BODY_MIN,
    _may_contain_replies,
    _prose,
    _title,
    declares_article,
)
from hearth.engine.snapshot.dom import with_children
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


def _replies(node: Node) -> frozenset[int]:
    if _may_contain_replies(node):
        return frozenset({id(node)})
    return frozenset(i for child in node.children for i in _replies(child))


def _story_end(root: Node) -> tuple[Node, ...]:
    """The path to the last named body container, when those containers hold the story."""
    found: list[tuple[Node, ...]] = []
    _bodies(root, found)
    prose = [(path, _prose(path[-1])) for path in found]
    held = sum(chars for _, chars in prose)
    total = _prose(root, _replies(root))
    if held < _BODY_MIN or held < total * _BODY_SHARE:
        return ()
    return next(path for path, chars in reversed(prose) if chars)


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
    path = _story_end(root)
    if len(path) < 2:
        return root, 0
    return _cut(root, path, _title(root, snapshot))
