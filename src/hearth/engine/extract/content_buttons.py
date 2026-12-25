"""A button that holds content is a card, not a command.

Listing pages make each entry one `<button>` that opens its details: a picture, a heading, two
lines and a price. `_DROP` removes buttons, so a catalogue of 2,495 such cards read as 13 words
(2026-12-24; its lines also waited at opacity 0 for the pointer, which `hidden_text` reads once
the cards stay). The structure tells a card from a command, whatever its words are.
"""

from dataclasses import dataclass, field, replace

from hearth.engine.extract.button_dates import is_control
from hearth.engine.extract.inline_text import BLOCK_TAGS
from hearth.engine.extract.text_leaf import hidden_by_style
from hearth.engine.snapshot.page import Node

_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_SKIPPED = frozenset(
    {"script", "style", "template", "noscript", "svg", "select", "textarea", "button"}
)
# "Add to cart" with a price under it is two lines; a card without a heading has more. So has a
# plan or a seat to choose, where a filter is a name with its count ("Ferns", "24 results").
_LINES = 3
_CHARS = 60


@dataclass(slots=True)
class _Shown:
    """The button's shown lines: how many stand in a heading and outside one, and their text."""

    headings: set[int] = field(default_factory=set)
    others: set[int] = field(default_factory=set)
    chars: int = 0


def _starts_line(node: Node) -> bool:
    if display := node.styles.get("display"):
        return not display.startswith("inline") and display != "contents"
    return node.tag in BLOCK_TAGS


def _collect(node: Node, line: int, heading: bool, shown: _Shown) -> None:
    for child in node.children:
        if child.tag in _SKIPPED or hidden_by_style(child):
            continue
        if child.tag == "#text":
            if child.rect is not None and (text := child.text.strip()):
                (shown.headings if heading else shown.others).add(line)
                shown.chars += len(text)
            continue
        below = id(child) if _starts_line(child) else line
        _collect(child, below, heading or child.tag in _HEADINGS, shown)


def content_button(node: Node, *, blocked: bool) -> Node:
    """The card as a plain block, or the button itself when it is only a control.

    `blocked` is true in code, a picker, a feedback form, a menu, a dialog or navigation.
    """
    if (
        node.tag != "button"
        or blocked
        or "aria-expanded" in node.attrs
        or "aria-haspopup" in node.attrs
    ):
        return node
    shown = _Shown()
    _collect(node, id(node), False, shown)
    titled = shown.headings and shown.others and not is_control(node)
    if titled or (len(shown.headings) + len(shown.others) >= _LINES and shown.chars >= _CHARS):
        return replace(node, tag="div")
    return node
