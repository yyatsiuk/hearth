"""A table of weekdays keeps every day when the page shows only today's row.

restaurantguru.com draws its opening hours as a table of seven rows and hides all but
today's until a click; the reading had an "Opening hours" heading over one row,
"Thursday 11AM-11PM" (2026-11-26). The hidden rows are in the document and belong to the
table on the page, so they are read, without the copies the visible row also hides (a
short day name beside the full one). Other hidden table rows (a filter's, a pager's)
are left alone: only a table whose rows name the days of the week is opened.
"""

import re

from hearth.engine.snapshot.dom import with_children
from hearth.engine.snapshot.page import Node, walk

_DAY = re.compile(r"\b(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?\b", re.I)
_MIN_DAYS = 3


def _rows(node: Node) -> list[Node]:
    return [child for child in node.children if child.tag == "tr"]


def _hidden_classes(row: Node) -> set[str]:
    """Class names of the parts a shown row hides (a short day name beside the full one)."""
    found: set[str] = set()
    pending = list(row.children)
    while pending:
        part = pending.pop()
        if part.tag == "#text":
            continue
        if part.rect is None and part.attrs.get("class"):
            found.add(part.attrs["class"])
            continue
        pending.extend(part.children)
    return found


def _without(node: Node, classes: set[str]) -> Node:
    children = tuple(
        _without(child, classes)
        for child in node.children
        if child.tag == "#text" or child.attrs.get("class") not in classes
    )
    return with_children(node, children)


def weekday_rows(node: Node) -> Node | None:
    """The table body with its hidden weekday rows ready to read, or None."""
    if node.tag not in {"table", "tbody"}:
        return None
    rows = _rows(node)
    shown = [row for row in rows if row.rect is not None]
    if not shown or len(shown) == len(rows):
        return None
    # Word by word: the text of separate nodes runs together ("SundaySun").
    texts = (n.text for row in rows for n in walk(row) if n.tag == "#text")
    days = {m.group(0)[:3].casefold() for text in texts for m in _DAY.finditer(text)}
    if len(days) < _MIN_DAYS:
        return None
    classes = set().union(*(_hidden_classes(row) for row in shown))
    return with_children(node, tuple(_without(row, classes) for row in node.children))
