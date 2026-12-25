"""What the names in the markup say: publisher markers for an article and for its text, and which
names are not the site's words at all but the name of the thing a box describes."""

from __future__ import annotations

import re

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk

# The container a site names as the article's text ("post-content", "article-body").
_BODY_NAME = re.compile(r"\b(?:article|post|entry|story)[ _-]?(?:body|content|text)\b")

_ARTICLE_TYPES = re.compile(r"schema\.org/(?:News|Blog|Tech|Scholarly|Opinion)?(?:Article|Posting)")
# The parts of a class or id: "module-parameter-follow", "Pump.share", "share-instance_method".
_PARTS = re.compile(r"[^\W_]+(?:_[^\W_]+)*")
# Where a reference entry has written its name.
_OPENING = 100


def _called(name: str, text: str) -> bool:
    """Whether the text writes the word as a method, `share(depth)`; "follow(12)" is a count and
    "copyright(c)" a sign."""
    start = text.find(name)
    while start >= 0:
        before, after = text[max(start - 1, 0) : start], text[start + len(name) :]
        if after.startswith("(") and not (before.isalnum() or before == "_"):
            return not after[1:2].isdigit() and not after.lower().startswith("(c)")
        start = text.find(name, start + 1)
    return False


def _site_part(part: str, opening: str) -> str:
    if _called(part, opening):
        return ""
    return "_".join("" if _called(piece, opening) else piece for piece in part.split("_"))


def site_names(node: Node, named: str) -> str:
    """These names of a box without the name of the method whose signature the box holds.

    A reference names an entry after its method (`id="basin-share"`, `share(depth)`), and that
    word says nothing about what the box is for.
    """
    opening = text_content(node).lstrip()[:_OPENING]
    return _PARTS.sub(lambda part: _site_part(part[0], opening), named)


def element_names(node: Node) -> str:
    return f"{node.attrs.get('class', '')} {node.attrs.get('id', '')}".lower()


def is_article_body(node: Node) -> bool:
    """Whether the publisher marks the container as the story text."""
    if not node.attrs:
        return False
    return node.attrs.get("itemprop", "").lower() == "articlebody" or bool(
        _BODY_NAME.search(element_names(node))
    )


def declares_article(root: Node) -> bool:
    """Whether the page's own metadata calls it an article (Open Graph, schema.org)."""
    for node in walk(root):
        if not node.attrs:  # every marker is an attribute
            continue
        if node.tag == "meta":
            key = (node.attrs.get("property") or node.attrs.get("name") or "").strip().lower()
            if key == "og:type" and node.attrs.get("content", "").strip().lower() == "article":
                return True
            if key in {"article:published_time", "article:modified_time"}:
                return True
        elif _ARTICLE_TYPES.search(node.attrs.get("itemtype", "")):
            return True
    return False


def is_archive(root: Node) -> bool:
    """Whether the page's own body class says it is an archive (WordPress: category, tag, date).

    Some of them declare og:type article all the same; the posts they list are the page.
    """
    return any(
        node.tag == "body" and "archive" in node.attrs.get("class", "").lower().split()
        for node in walk(root)
    )
