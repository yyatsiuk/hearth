"""A button that stands as a word in a line of text is read with the line.

A page puts a journal's name, or an author's, on a button that opens a small card: "[Name]. 2016
Jun 3" or "[Name], [Name], [Name]". The reading leaves buttons out as commands, so the reference
began with a full stop and the list of authors was a row of commas (2026-12-26). The sentence's
own mark tells such a word from a command: it follows the button at once, on the same line. The
place on the page decides that, since each author can be a box of its own in a row.
"""

from dataclasses import replace

from hearth.engine.extract.button_dates import is_control
from hearth.engine.extract.text_leaf import hidden_by_style
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, walk

# With the full-width comma and semicolon, and the marks of Chinese and Japanese.
_COMMAS = (",", "\uff0c", "\u3001")
_MARKS = (*_COMMAS, ".", ";", "\u3002", "\uff1b")
# A name or a title. A card with several lines is content_buttons.py's.
_CHARS = 100
_APART = frozenset({"absolute", "fixed"})
# The space a row leaves between a word and the mark after it, as a share of the line's height (a
# capture can be at twice the size); a command stands farther away.
_GAP = 0.6
# A text at least this many times the button's height has several lines and starts at their left.
_WRAPPED = 1.9


def read_word_buttons(snapshot: PageSnapshot) -> PageSnapshot:
    if not any(node.tag == "button" for node in walk(snapshot.root)):
        return snapshot
    words = _words(_shown(snapshot.root))
    return replace(snapshot, root=_as_text(snapshot.root, words)) if words else snapshot


def _shown(root: Node) -> list[Node]:
    """The page's shown texts and buttons, in page order."""
    found: list[Node] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.tag == "#text":
            if node.rect is not None and node.text.strip():
                found.append(node)
        elif hidden_by_style(node) or node.styles.get("position") in _APART:
            continue
        elif node.tag == "button":
            found.append(node)
        else:
            stack.extend(reversed(node.children))
    return found


def _words(shown: list[Node]) -> set[int]:
    found = set()
    for before, node, after in zip([None, *shown], shown, [*shown[1:], None], strict=False):
        if node.tag != "button" or node.rect is None or not _nameable(node):
            continue
        ends = after and _text(after).startswith(_MARKS) and _follows(node.rect, after.rect)
        follows = (
            before
            and _text(before).endswith(_COMMAS)
            and (_follows(before.rect, node.rect) or _next_line(before.rect, node.rect))
        )
        if ends or follows:
            found.add(id(node))
    return found


def _text(node: Node) -> str:
    return node.text.strip() if node.tag == "#text" else ""


def _nameable(button: Node) -> bool:
    return not is_control(button) and 0 < len(text_content(button).strip()) <= _CHARS


def _follows(left: Rect | None, right: Rect | None) -> bool:
    """Whether the right box goes on where the left one ends, on the same line."""
    if left is None or right is None:
        return False
    if right.height >= left.height * _WRAPPED:
        return abs(right.y - left.y) < left.height
    if left.height >= right.height * _WRAPPED:
        return abs(left.y + left.height - right.y - right.height) < right.height
    level = right.y <= left.y + left.height / 2 <= right.y + right.height
    return level and abs(right.x - left.x - left.width) <= left.height * _GAP


def _next_line(left: Rect | None, right: Rect | None) -> bool:
    """Whether a row wrapped between the two: the right box begins the line below."""
    if left is None or right is None:
        return False
    return right.x < left.x and 0 <= right.y - left.y - left.height <= left.height


def _as_text(node: Node, words: set[int]) -> Node:
    if id(node) in words:
        return replace(node, tag="span")
    return with_children(node, tuple(_as_text(child, words) for child in node.children))
