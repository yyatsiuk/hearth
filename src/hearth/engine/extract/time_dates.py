"""A `<time>` that shows no year says the day its own attribute states.

Social posts and feeds write "Nov 9", "3d" or "2 hours ago" inside a `<time>` whose `datetime`
holds the whole date. The page states the day exactly, and an agent that reads only the
Markdown cannot tell which year it is. The day follows the shown text: `Nov 9 (2026-11-09)`.
It is a pure function of the tree.
"""

from dataclasses import replace

from hearth.engine.extract.time_text import date_free, has_year, stated_day
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node

# Text in code is data, not a page's own words; it keeps exactly what it shows.
_CODE = frozenset({"pre", "code", "kbd", "samp", "textarea"})


def _after_text(node: Node, suffix: str) -> Node | None:
    """The node with `suffix` after its last words, ahead of any whitespace that ends it."""
    if node.tag == "#text":
        body = node.text.rstrip()
        return replace(node, text=body + suffix + node.text[len(body) :]) if body else None
    for index in range(len(node.children) - 1, -1, -1):
        if (changed := _after_text(node.children[index], suffix)) is not None:
            children = (*node.children[:index], changed, *node.children[index + 1 :])
            return replace(node, children=children)
    return None


def _annotated(node: Node) -> Node:
    day = stated_day(node.attrs.get("datetime", ""))
    shown = " ".join(text_content(node).split())
    # No text, a text with its year, a clock or a bare day number: nothing to add.
    if not day or not shown or has_year(shown) or date_free(shown):
        return node
    return _after_text(node, f" ({day})") or node


def with_stated_days(node: Node, *, skip: bool = False) -> Node:
    """The tree with each year-less `<time>` followed by the day its `datetime` states.

    `skip` is set below code and below another `<time>`, which is annotated once as a whole.
    """
    inner = skip or node.tag in _CODE or node.tag == "time"
    children = tuple(with_stated_days(child, skip=inner) for child in node.children)
    result = with_children(node, children)
    return result if skip or node.tag != "time" else _annotated(result)
