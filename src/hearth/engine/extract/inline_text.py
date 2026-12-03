"""Words that a page shows apart stay apart in the text; a phone link shows its number.

Items of a flex or grid row are separate boxes, but their text has no space between
them when the markup has none: victorymed.com's "Saturday" and "9:00 am - 5:00 pm" read
"Saturday9:00 am", so a question for Saturday did not match it (2026-11-26). A phone
number written only into a `tel:` link ("Call Us") was dropped with the link, which
hearth reduces to its label (thumbsuprooter.com). Both are pure functions of the tree.
"""

import re
from urllib.parse import unquote

from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node

_FLEX = frozenset({"flex", "inline-flex", "grid", "inline-grid"})
# The element names the Markdown emitter lays out as blocks (distill._BLOCKS and headers).
_BLOCK_NAMES = """p div section article aside main body header footer nav figure figcaption
table tr td th thead tbody ul ol li dl dt dd pre blockquote details summary h1 h2 h3 h4 h5 h6
hr form"""
BLOCK_TAGS = frozenset(_BLOCK_NAMES.split())
_CODE = frozenset({"pre", "code"})
_NUMBER = re.compile(r"^\+?[\d\s().-]{7,24}$")
# Scripts written without spaces between words (Chinese, Japanese) are left as they are.
_SPACED_SCRIPT_END = 0x2E80


def _edge(node: Node, *, last: bool) -> str:
    if node.tag == "#text":
        text = node.text.rstrip("\n") if last else node.text.lstrip("\n")
        return (text[-1] if last else text[0]) if text else ""
    for child in reversed(node.children) if last else node.children:
        if char := _edge(child, last=last):
            return char
    return ""


def _touch(left: str, right: str) -> bool:
    """Two letters or a letter and a digit would read as one word."""
    if not left or not right or not (left.isalnum() and right.isalnum()):
        return False
    if max(ord(left), ord(right)) >= _SPACED_SCRIPT_END:
        return False
    return left.isalpha() or right.isalpha()


def _inline(node: Node) -> bool:
    # A block element already starts a line of its own in the Markdown.
    return node.tag == "#text" or node.tag not in BLOCK_TAGS


def _gapped(children: tuple[Node, ...]) -> tuple[Node, ...]:
    result: list[Node] = []
    for child in children:
        if (
            result
            and _inline(result[-1])
            and _inline(child)
            and _touch(_edge(result[-1], last=True), _edge(child, last=False))
        ):
            result.append(Node("#text", text=" ", rect=child.rect))
        result.append(child)
    return tuple(result)


def _phone_number(node: Node) -> str:
    href = node.attrs.get("href", "")
    if node.tag != "a" or href[:4].lower() != "tel:":
        return ""
    number = " ".join(unquote(href[4:]).split(";", 1)[0].split())
    return number if _NUMBER.match(number) else ""


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _with_number(node: Node, children: tuple[Node, ...]) -> tuple[Node, ...]:
    number = _phone_number(node)
    if not number:
        return children
    label = text_content(node).strip()
    # An icon link has no label to stand beside; a label that shows the number needs none.
    if not label or _digits(number)[-7:] in _digits(label):
        return children
    return (*children, Node("#text", text=f" {number}", rect=node.rect))


def spaced(node: Node, in_code: bool = False) -> Node:
    """The tree with flex items kept apart and phone links showing their numbers."""
    in_code = in_code or node.tag in _CODE
    children = tuple(spaced(child, in_code) for child in node.children)
    if not in_code and node.styles.get("display") in _FLEX:
        children = _gapped(children)
    return with_children(node, _with_number(node, children))
