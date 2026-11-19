"""Line breaks a code block shows through layout rather than through newline characters.

Some highlighters draw each source line as its own block (`<span class="line">` with
`display: block`) and put no newline text between them; the browser shows one line per
block, but the text alone runs every line together (pydantic.dev's documentation). A
copy of the page's text in a browser keeps the breaks, so the reader keeps them too.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from hearth.engine.snapshot import Node, Rect, _with_children, text_content

# Displays that start a new line box; "inline-block" and "contents" stay on the line.
_LINE_DISPLAYS = {"block", "flex", "grid", "list-item", "table", "table-row", "flow-root"}
# Line-number gutters print no code, so they do not open a line (the emitter drops them).
_GUTTER = re.compile(r"gutter|line-?numbers?|linenos?", re.IGNORECASE)


def number_gutter(tag: str, items: Sequence[str]) -> bool:
    """A list whose items are the line numbers 1, 2, 3...: a gutter whatever its class.

    CSDN draws its line numbers as `<ul class="pre-numbering">` beside the code.
    """
    numbers = [str(number) for number in range(1, len(items) + 1)]
    return tag in {"ul", "ol"} and bool(items) and [item.strip() for item in items] == numbers


def _gutter(node: Node) -> bool:
    if _GUTTER.search(node.attrs.get("class", "")):
        return True
    items = [child for child in node.children if text_content(child).strip()]
    return all(item.tag == "li" for item in items) and number_gutter(
        node.tag, [text_content(item) for item in items]
    )


def _is_line(node: Node) -> bool:
    # A ::before box (Stripe's code frame) is decoration, not a line of the code.
    return (
        node.tag != "#text"
        and not node.tag.startswith("::")
        and node.styles.get("display") in _LINE_DISPLAYS
        and node.styles.get("position") not in {"absolute", "fixed"}
        and not _gutter(node)
    )


# Marks the newline that stands for a <br>, which a browser ignores at the end of a line.
_BREAK = "data-code-break"


def _newline(near: Node, attrs: dict[str, str] | None = None) -> Node:
    rect = near.rect or Rect(0, 0, 0, 0)
    return Node(tag="#text", text="\n", attrs=attrs or {}, rect=Rect(rect.x, rect.y, 0, 0))


def _without_final_break(node: Node) -> Node:
    """`node` without a <br> that ends it: a line's last break draws no extra line.

    Slate gives an empty code line a placeholder `<br>` (spa-wandb-layernorm), and the line
    block itself already ends the line.
    """
    for index in range(len(node.children) - 1, -1, -1):
        child = node.children[index]
        if child.tag == "#text" and _BREAK in child.attrs:
            return replace(node, children=node.children[:index] + node.children[index + 1 :])
        if not text_content(child):
            continue
        if child.tag == "#text":
            return node
        trimmed = _without_final_break(child)
        if trimmed is child:
            return node
        children = (*node.children[:index], trimmed, *node.children[index + 1 :])
        return replace(node, children=children)
    return node


def code_lines(node: Node) -> Node:
    """`node` with a newline text node wherever a line begins without one."""
    # The emitter reads code as text, and <br> has none (habr.com code blocks).
    if node.tag == "br":
        return _newline(node, {_BREAK: ""})
    if node.tag == "#text" or not node.children:
        return node
    children = tuple(code_lines(child) for child in node.children)
    if not any(_is_line(child) for child in children):
        return _with_children(node, children)
    result: list[Node] = []
    unbroken = False  # the current line has begun and no newline has ended it
    previous_line = False
    for original in children:
        line = _is_line(original)
        child = _without_final_break(original) if line else original
        text = text_content(child)
        gutter = _gutter(child)
        # An empty inline (Astro leaves "" between lines) neither opens nor ends a line.
        if not line and (not text or gutter):
            result.append(child)
            continue
        if (line or previous_line) and unbroken and not text.startswith("\n"):
            result.append(_newline(child))
        result.append(child)
        # An empty line block is still a line: the next one starts below it.
        unbroken = not text.endswith("\n") if text else line
        previous_line = line
    return replace(node, children=tuple(result))
