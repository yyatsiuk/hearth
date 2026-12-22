"""Bare text nodes, which are half of a page's nodes, answer a tree pass without being read.

A bare text node has the tag `#text`, no attributes and no children. A pass that decides by
tag, role, class or descendants therefore has nothing to do to it, and returns it as it is.
"""

from collections.abc import Mapping

from hearth.engine.snapshot.page import Node


def bare_text(node: Node) -> bool:
    return node.tag == "#text" and not node.attrs and not node.children


def only_text(node: Node, named: Mapping[int, object]) -> bool:
    """Whether the visibility walk has nothing to ask of the children but which are shown.

    True for no children, and for bare text that no collapsed panel names by id (`named`).
    """
    children = node.children
    return all(map(bare_text, children)) and (
        not named or named.keys().isdisjoint(map(id, children))
    )


def shown_texts(node: Node, *, reveal: bool, deferred_layout: bool) -> tuple[Node, ...]:
    """The bare text children the visibility walk keeps (`only_text` holds for `node`)."""
    return tuple(
        child
        for child in node.children
        if text_shows(child, reveal=reveal, deferred_layout=deferred_layout)
    )


def hidden_by_style(node: Node) -> bool:
    """Whether the node's own computed style keeps it from being seen."""
    styles = node.styles
    return bool(styles) and (
        styles.get("visibility") in {"hidden", "collapse"}
        or styles.get("display") == "none"
        or (styles.get("opacity") == "0" and not node.was_visible)
    )


def text_shows(node: Node, *, reveal: bool, deferred_layout: bool) -> bool:
    """Whether the visibility walk keeps a bare text node.

    Its readers of tables, buttons, forms, widgets and option groups cannot apply, which
    leaves only whether the text is shown: read with hidden content (`reveal`), or not hidden
    and either laid out or in content Chrome had not laid out yet (`deferred_layout`).
    """
    if reveal:
        return True
    if hidden_by_style(node):
        return False
    return (
        node.rect is not None or deferred_layout or node.styles.get("content-visibility") == "auto"
    )
