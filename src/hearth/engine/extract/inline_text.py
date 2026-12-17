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
from hearth.engine.snapshot.page import Node, Rect

# Boxes the page itself puts apart: the right one starts below this share of the left one's
# height, or leaves a gap wider than both this share of the smaller height and _GAP pixels.
# A floated drop cap (display block) is placed by margins that say nothing about words, so only
# the line evidence counts for it; a superscript or a subscript always belongs to its word.
_LINE = 0.7
# The box of a text covers all its lines, so whatever follows a paragraph on its last line also
# starts "below" it ("... and ends in H" + "2"). Only a left box under this many times the
# height of the right one is a single line, and only then is a lower start a new line.
_ONE_LINE = 1.9
_GAP = 3.0
# A text box is at least this many times its height wide per letter (the first four letters).
_LETTER = 0.1
_GAP_SHARE = 0.2
# Two digits may be one number with each digit in a box of its own (a counter), so they need a
# gap as wide as the text is high to be two numbers ("Version 12.52" and "2d ago").
_NUMBER_GAP = 1.0
_MARKS = frozenset({"sub", "sup"})
_BLOCKY = frozenset({"block", "flow-root", "list-item"})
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
# Thai, Lao, Tibetan, Burmese and Khmer have no spaces either, and wrap inside a phrase.
_UNSPACED = re.compile("[\u0e00-\u109f\u1780-\u17ff]")


def _edge(node: Node, *, last: bool) -> str:
    if node.tag == "#text":
        text = node.text.rstrip("\n") if last else node.text.lstrip("\n")
        return (text[-1] if last else text[0]) if text else ""
    for child in reversed(node.children) if last else node.children:
        if char := _edge(child, last=last):
            return char
    return ""


def _touch(left: str, right: str) -> bool:
    """Two letters, two digits or one of each would read as one word or one number."""
    if not left or not right or not (left.isalnum() and right.isalnum()):
        return False
    return max(ord(left), ord(right)) < _SPACED_SCRIPT_END


def _inline(node: Node) -> bool:
    # A block element already starts a line of its own in the Markdown.
    return node.tag == "#text" or node.tag not in BLOCK_TAGS


def _chain(node: Node, *, last: bool) -> tuple[Node, ...]:
    """The nodes from this one down to the text that holds its edge character."""
    if node.tag == "#text":
        text = node.text.rstrip("\n") if last else node.text.lstrip("\n")
        return (node,) if text else ()
    for child in reversed(node.children) if last else node.children:
        if found := _chain(child, last=last):
            return (node, *found)
    return ()


def _real(node: Node) -> Rect | None:
    """The box of a text, unless it is too narrow for its letters (clipped, wrapped by force)."""
    rect = node.rect
    if rect is None or rect.height <= 0:
        return None
    return rect if rect.width >= _LETTER * rect.height * min(len(node.text.strip()), 4) else None


def _shown_apart(left: Node, right: Node, *, numbers: bool) -> bool:
    """Whether the page puts the two touching items on different lines or leaves a gap.

    A page read without boxes has no evidence, and neither have boxes that abut on one line
    (the brand and the model of a product card that read "YETIRambler" still do).
    """
    chains = _chain(left, last=True), _chain(right, last=False)
    a, b = (_real(chain[-1]) if chain else None for chain in chains)
    if a is None or b is None or _UNSPACED.match(_edge(right, last=False)):
        return False
    nodes = [node for chain in chains for node in chain]
    if any(node.tag in _MARKS for node in nodes):
        return False
    if a.height < _ONE_LINE * b.height and b.y >= a.y + _LINE * a.height:
        return True
    if any(node.styles.get("display") in _BLOCKY for node in nodes):
        return False
    share = _NUMBER_GAP if numbers else _GAP_SHARE
    return b.x - (a.x + a.width) > max(_GAP, share * min(a.height, b.height))


def _apart(left: Node, right: Node, *, flex: bool, numbers: bool) -> bool:
    """Items of a flex row are apart, except two digits: a counter boxes each digit."""
    return (flex and not numbers) or _shown_apart(left, right, numbers=numbers)


def _gapped(children: tuple[Node, ...], *, flex: bool) -> tuple[Node, ...]:
    result: list[Node] = []
    previous: Node | None = None
    for child in children:
        if (
            previous is not None
            and _inline(previous)
            and _inline(child)
            and _touch(end := _edge(previous, last=True), start := _edge(child, last=False))
            and _apart(previous, child, flex=flex, numbers=end.isdigit() and start.isdigit())
        ):
            result.append(Node("#text", text=" ", rect=child.rect))
        result.append(child)
        # A comment is no item: the items on either side of it still touch.
        if child.tag != "#comment":
            previous = child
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
    if not in_code:
        children = _gapped(children, flex=node.styles.get("display") in _FLEX)
    return with_children(node, _with_number(node, children))
