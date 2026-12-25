"""A button that shows a date is reading material; a date picker's buttons are controls.

Social posts put their timestamp in a button (`<button><time datetime=...>Nov 9</time></button>`),
and `_DROP` removes buttons. The page states the date, so the date is kept and the button's other
words ("Reply", "Edited") are not.
"""

import re
from dataclasses import replace

from hearth.engine.extract.time_text import date_free
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_YEAR = r"(?:19|20)\d{2}"
_FULL_DATE = (
    rf"(?:{_MONTH}\.?\s+\d{{1,2}},?\s+{_YEAR}"
    rf"|\d{{1,2}}\s+{_MONTH}\.?,?\s+{_YEAR}"
    rf"|{_YEAR}-\d{{2}}-\d{{2}})"
)
_WEEKDAY = r"(?:(?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)[a-z]*\.?,?\s+)?"
_CLOCK = r"(?:,?\s+(?:at\s+)?\d{1,2}:\d{2}(?::\d{2})?(?:\s?[ap]\.?m\.?)?(?:\s+[A-Z]{2,4})?)?"
# A button whose whole text is one full date, with its year, weekday or clock if it has them.
_WHOLE_DATE = re.compile(rf"{_WEEKDAY}{_FULL_DATE}{_CLOCK}\.?", re.I)
# Calendars and pickers list their days as buttons; their ancestors give them away.
_PICKER_ROLES = frozenset(
    {"grid", "listbox", "menu", "menubar", "radiogroup", "tablist", "toolbar", "combobox"}
)
_PICKER_NAME = re.compile(
    r"calendar|date[-_ ]?(?:picker|range|select|chooser|strip)|day[-_ ]?picker|month[-_ ]?picker"
    r"|choose (?:a )?date|select (?:a )?date|pick (?:a )?date",
    re.I,
)
# A button that is chosen, disabled or one choice among several is a control, whatever it shows.
_STATE_ATTRS = ("disabled", "aria-pressed", "aria-selected", "aria-checked")
_CHOICE_ROLES = frozenset({"option", "radio", "tab", "menuitem", "menuitemradio", "checkbox"})


def is_picker(node: Node) -> bool:
    """Whether the element holds a calendar, a date picker or another set of choices."""
    if not node.attrs:
        return False
    if node.attrs.get("role") in _PICKER_ROLES:
        return True
    names = " ".join(node.attrs.get(k, "") for k in ("class", "id", "aria-label"))
    return _PICKER_NAME.search(names) is not None


def is_control(node: Node) -> bool:
    """Whether the button shows a state or is one choice among several."""
    return any(a in node.attrs for a in _STATE_ATTRS) or node.attrs.get("role") in _CHOICE_ROLES


def _times(node: Node) -> list[Node]:
    """The outermost `<time>` elements below a node, in reading order."""
    found: list[Node] = []
    pending = list(reversed(node.children))
    while pending:
        child = pending.pop()
        if child.tag == "time":
            found.append(child)
        else:
            pending.extend(reversed(child.children))
    return found


def _names_a_day(time: Node) -> bool:
    text = " ".join(text_content(time).split())
    # A duration ("PT3M") is a length, not a day; clocks and day numbers carry no date.
    return bool(text) and not date_free(text) and not time.attrs.get("datetime", "").startswith("P")


def dated_button(node: Node, *, blocked: bool) -> Node:
    """The button's dates as a plain span, or the button itself when it is only a control.

    `blocked` is true inside a picker or code, where a date on a button is not the page's own.
    """
    if node.tag != "button" or blocked or is_control(node):
        return node
    kept: list[Node] = []
    for time in filter(_names_a_day, _times(node)):
        kept.extend((Node("#text", text=" ", rect=node.rect), time) if kept else (time,))
    if not kept and _WHOLE_DATE.fullmatch(" ".join(text_content(node).split())):
        return replace(node, tag="span")
    return replace(node, tag="span", children=tuple(kept)) if kept else node
