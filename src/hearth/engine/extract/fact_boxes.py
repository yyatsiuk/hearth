"""A column of labelled facts beside the text is the page's own, not its menu.

A film's page keeps "**Budget** $25,000,000" and "**Revenue** $28,341,469" in a narrow column at
the edge, above a cloud of keyword links. The links and the place made the whole column a menu
(2026-12-26). Three plain values, each after its label, keep it; its parts are judged alone.
"""

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk

_ROWS = frozenset({"p", "li", "div"})
_LABELS = frozenset({"strong", "b"})
_LABEL_CHARS = 40
_FACTS = 3


def _is_fact(node: Node) -> bool:
    """A bold label and, on the same row, a value that leads nowhere."""
    if node.tag not in _ROWS:
        return False
    parts = [c for c in node.children if c.tag != "#text" or c.text.strip()]
    if len(parts) < 2 or parts[0].tag not in _LABELS or parts[-1].tag != "#text":
        return False
    label = text_content(parts[0]).strip()
    return 0 < len(label) <= _LABEL_CHARS and not any(n.tag == "a" for n in walk(node))


def holds_facts(node: Node) -> bool:
    found, stack = 0, [node]
    while stack and found < _FACTS:
        item = stack.pop()
        if item.tag != "a":  # a row inside a link leads somewhere, as a news line does
            found += _is_fact(item)
            stack.extend(item.children)
    return found >= _FACTS
