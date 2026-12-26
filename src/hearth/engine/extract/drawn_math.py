"""Formulas a page draws with no text of their own, read from the hidden MathML beside them.

MathJax over MathML (as on Wikipedia) moves the served `<math>` into a hidden element and draws
an `mjx-container` next to it that holds neither text nor MathML: the hidden node is the only
source of the formula, and the drawing is its place.
"""

from hearth.engine.content import HIDDEN_STYLE
from hearth.engine.extract.text_leaf import hidden_by_style
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node


def _hidden(node: Node) -> bool:
    # Inside a panel that is read closed, Chrome computes no style: only the attribute says it.
    return hidden_by_style(node) or HIDDEN_STYLE.search(node.attrs.get("style", "")) is not None


def _holds_math(node: Node) -> bool:
    return node.tag == "math" or any(map(_holds_math, node.children))


def _drawing(node: Node) -> bool:
    """A math node (markdown_math.py) with nothing to write it from, and itself shown."""
    drawn = node.tag == "mjx-container" or "katex" in node.attrs.get("class", "").split()
    return (
        drawn
        and "data-tex" not in node.attrs
        and not hidden_by_style(node)
        and not _holds_math(node)
        and not text_content(node).strip()
    )


def _source(node: Node) -> Node | None:
    """The hidden `<math>` that `node` is, or that is all it holds."""
    if node.tag == "math":
        return node if _hidden(node) else None
    held = [c for c in node.children if c.tag != "#text" or c.text.strip()]
    if node.text.strip() or len(held) != 1 or held[0].tag != "math":
        return None
    return held[0] if _hidden(node) or _hidden(held[0]) else None


def drawn_formulas(node: Node) -> tuple[Node, int]:
    """`node` with each textless drawing replaced by its source, and how many sources moved."""
    drawings = [i for i, child in enumerate(node.children) if _drawing(child)]
    if not drawings:
        return node, 0
    children = list(node.children)
    near = [i for i, c in enumerate(children) if c.tag != "#text" or c.text.strip()]
    moved: set[int] = set()
    for drawing in drawings:
        at = near.index(drawing)
        # The one before first; each source serves one drawing.
        for index in (*near[max(at - 1, 0) : at], *near[at + 1 : at + 2]):
            if index not in moved and (source := _source(children[index])) is not None:
                children[drawing] = source
                moved.add(index)
                break
    kept = tuple(c for i, c in enumerate(children) if i not in moved)
    return with_children(node, kept), len(moved)
