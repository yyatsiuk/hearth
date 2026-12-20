"""A short page whose body ends in a prompt to log in to read the rest.

A page showed its summary and key points, then one link whose label said to log in to read
more, and was read as the whole page (2026-12-19): `subscription_preview`
knows subscription offers, not a login that stands in for text. A masthead "Log in" is on
every page that has accounts, so the prompt must be the whole label of one element in the
page's body, and the page must be short enough to be a teaser.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hearth.engine.detect.constants import TEASER_UNITS
from hearth.engine.detect.subscription import SKIP_TAGS, skipped, surface

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node, PageSnapshot

_ACCOUNT = r"(?:log(?:ged)?[ -]?in|sign(?:ed)?[ -]?in)"
_REGISTER = r"(?: (?:or|and) (?:register|sign[ -]?up|create (?:a |an )?(?:free )?account|join))?"
_DOCUMENT = r"(?:article|story|text|content|document|post|paper|report|chapter)"
_REST = (
    r"(?:more|(?:the )?(?:full|rest|remainder|entire|complete)"
    rf"(?: {_DOCUMENT}| of (?:this|the) {_DOCUMENT})?"
    rf"|(?:this|the) (?:{_DOCUMENT}|page))"
)
# The whole label must say it: "Log in to comment" and "Log in to read more comments" are
# furniture of free pages, and prose about members is not a prompt standing in for the text.
_PROMPT = re.compile(
    rf"(?:please |you (?:must|need to|have to) (?:be )?)?{_ACCOUNT}{_REGISTER}(?: (?:now|here))?"
    rf" to (?:read|view|see|access|unlock) {_REST}"
    rf"|{_ACCOUNT}{_REGISTER} to continue reading(?: this {_DOCUMENT})?",
    re.I,
)
_CUE = re.compile(r"\bto (?:read|view|see|access|unlock|continue)\b", re.I)
# What stands beside the text rather than at its end.
_ASIDE_TAGS = SKIP_TAGS | {"aside"}
_ASIDE_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary"})
# The element that holds the whole label is the text's own parent or one a few levels up
# (a link in a paragraph in a notice), and a label is a few words.
_HOLDERS = 3
_LABEL_CHARS = 160
_LABEL_NODES = 40


def _label(node: Node) -> str | None:
    """The visible text of a small element, or None when it holds more than a label's worth."""
    parts: list[str] = []
    for count, (item, _) in enumerate(surface(node)):
        if count >= _LABEL_NODES:
            return None
        if item.rect is not None and item.text:
            parts.append(item.text)
    text = " ".join(" ".join(parts).split())
    return text if len(text) <= _LABEL_CHARS else None


def login_preview(snapshot: PageSnapshot, read: int) -> bool:
    """True when the visible body of a short page asks the reader to log in for the rest."""
    if read >= TEASER_UNITS:
        return False
    pending: list[tuple[Node, tuple[Node, ...]]] = [(snapshot.root, ())]
    while pending:
        node, above = pending.pop()
        if skipped(node, _ASIDE_TAGS) or node.attrs.get("role") in _ASIDE_ROLES:
            continue
        if node.tag == "#text" and node.rect is not None and _CUE.search(node.text):
            for holder in (node, *reversed(above)):
                label = _label(holder)
                if label is not None and _PROMPT.fullmatch(label.rstrip(" .!")):
                    return True
        nearest = (*above[-(_HOLDERS - 1) :], node)
        pending.extend((child, nearest) for child in reversed(node.children))
    return False
