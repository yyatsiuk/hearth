"""Publisher markers for the text of an article."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node

# The container a site names as the article's text ("post-content", "article-body").
_BODY_NAME = re.compile(r"\b(?:article|post|entry|story)[ _-]?(?:body|content|text)\b")


def element_names(node: Node) -> str:
    return f"{node.attrs.get('class', '')} {node.attrs.get('id', '')}".lower()


def is_article_body(node: Node) -> bool:
    """Whether the publisher marks the container as the story text."""
    return node.attrs.get("itemprop", "").lower() == "articlebody" or bool(
        _BODY_NAME.search(element_names(node))
    )
