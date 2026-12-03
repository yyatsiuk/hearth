"""Retain rendered, identified articles when a virtualized thread replaces them with headings."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node


@dataclass(frozen=True, slots=True)
class ArticleHistory:
    articles: tuple[Node, ...] = ()
    truncated: bool = False
    document_id: int | None = None


def _nodes(root: Node) -> Iterator[Node]:
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.children))


def _hidden(root: Node) -> bool:
    return (
        root.styles.get("display") == "none"
        or root.styles.get("visibility") in {"hidden", "collapse"}
        or root.styles.get("opacity") == "0"
    )


def _rendered(root: Node) -> Node | None:
    if _hidden(root):
        return None
    children = tuple(kept for child in root.children if (kept := _rendered(child)) is not None)
    # Deferred layout omits both hidden styles and boxes; retain only actually laid-out text.
    text = root.text if root.rect and root.rect.width > 0 and root.rect.height > 0 else ""
    if not children and not text and root.rect is None:
        return None
    return replace(root, text=text, children=children)


def _partial_deferred(root: Node, deferred: bool = False) -> bool:
    if _hidden(root):
        return False
    deferred = deferred or root.styles.get("content-visibility") == "auto"
    if deferred and root.text.strip() and root.rect is None:
        return True
    return any(_partial_deferred(child, deferred) for child in root.children)


def remember_articles(root: Node, history: ArticleHistory) -> ArticleHistory:
    if history.document_id != root.backend_node_id:
        history = ArticleHistory(document_id=root.backend_node_id)
    candidates = []
    partial = set()
    pending = [root]
    while pending:
        node = pending.pop()
        if node.frame_url or _hidden(node):
            continue
        if (
            node.tag == "article"
            and node.attrs.get("id")
            and node.rect
            and (rendered := _rendered(node))
            and any(child.text.strip() for child in _nodes(rendered))
        ):
            candidates.append(rendered)
            if _partial_deferred(node):
                partial.add(node.attrs["id"])
        pending.extend(reversed(node.children))
    # A repeated article stream can virtualize bodies (forum-discourse-pep703).
    if len(candidates) < 2 and not history.articles:
        return history
    articles = {node.attrs["id"]: node for node in history.articles}
    weights = {key: sum(1 for _ in _nodes(node)) for key, node in articles.items()}
    total = sum(weights.values())
    truncated = history.truncated
    for node in candidates:
        key = node.attrs["id"]
        # Keep the richest observed body when deferred layout provides only a partial view.
        if (
            key in articles
            and key in partial
            and sum(len(n.text) for n in _nodes(node))
            <= sum(len(n.text) for n in _nodes(articles[key]))
        ):
            continue
        weight = sum(1 for _ in _nodes(node))
        replacement_total = total - weights.get(key, 0) + weight
        # Bound retained DOM independently of the number/size of replacements during scrolling.
        if replacement_total > 20_000 or (key not in articles and len(articles) >= 128):
            truncated = True
            continue
        articles[key], weights[key], total = node, weight, replacement_total
    return ArticleHistory(tuple(articles.values()), truncated, root.backend_node_id)


def _placeholder(root: Node) -> bool:
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag in {"h1", "h2", "h3", "h4", "h5", "h6", "#comment"}:
            continue
        if node.text.strip():
            return False
        pending.extend(node.children)
    return True


def _restore(root: Node, articles: Mapping[str, Node]) -> Node:
    if not articles or root.frame_url:
        return root
    if (
        root.tag != "article"
        and (observed := articles.get(root.attrs.get("id", "")))
        and _placeholder(root)
    ):
        return observed
    return replace(root, children=tuple(_restore(child, articles) for child in root.children))


def restore_articles(root: Node, history: ArticleHistory) -> Node:
    if history.document_id != root.backend_node_id:
        return root
    return _restore(root, {node.attrs["id"]: node for node in history.articles})
