"""Publisher markers for an article and for its text."""

from __future__ import annotations

import re

from hearth.engine.snapshot.page import Node, walk

# The container a site names as the article's text ("post-content", "article-body").
_BODY_NAME = re.compile(r"\b(?:article|post|entry|story)[ _-]?(?:body|content|text)\b")

_ARTICLE_TYPES = re.compile(r"schema\.org/(?:News|Blog|Tech|Scholarly|Opinion)?(?:Article|Posting)")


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
