"""Line breaks a code block shows through layout rather than through newline characters.

Some highlighters draw each source line as its own block (`<span class="line">` with
`display: block`) and put no newline text between them; the browser shows one line per
block, but the text alone runs every line together (pydantic.dev's documentation). A
copy of the page's text in a browser keeps the breaks, so the reader keeps them too.
"""

import re
from dataclasses import replace

from hearth.engine.snapshot import Node, Rect, _with_children, text_content

# Displays that start a new line box; "inline-block" and "contents" stay on the line.
_LINE_DISPLAYS = {"block", "flex", "grid", "list-item", "table", "table-row", "flow-root"}
# Line-number gutters print no code, so they do not open a line (the emitter drops them).
_GUTTER = re.compile(r"gutter|line-?numbers?|linenos?", re.IGNORECASE)


def _is_line(node: Node) -> bool:
    # A ::before box (Stripe's code frame) is decoration, not a line of the code.
    return (
        node.tag != "#text"
        and not node.tag.startswith("::")
        and node.styles.get("display") in _LINE_DISPLAYS
        and node.styles.get("position") not in {"absolute", "fixed"}
        and not _GUTTER.search(node.attrs.get("class", ""))
    )


def _newline(near: Node) -> Node:
    rect = near.rect or Rect(0, 0, 0, 0)
    return Node(tag="#text", text="\n", rect=Rect(rect.x, rect.y, 0, 0))


def code_lines(node: Node) -> Node:
    """`node` with a newline text node wherever a block-laid-out line begins without one."""
    if node.tag == "#text" or not node.children:
        return node
    children = tuple(code_lines(child) for child in node.children)
    if not any(_is_line(child) for child in children):
        return _with_children(node, children)
    result: list[Node] = []
    unbroken = False  # the current line has begun and no newline has ended it
    previous_line = False
    for child in children:
        text = text_content(child)
        line = _is_line(child)
        gutter = bool(_GUTTER.search(child.attrs.get("class", "")))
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
