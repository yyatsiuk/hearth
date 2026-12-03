"""A posting's labelled overview panel: the `<dl>` of fields a job page shows beside its text.

usajobs.gov puts salary, pay scale and grade and the open and closing dates in an
"Overview" `<aside>` beside the announcement, and the reading leaves out that column as a
side rail, so its replies had none of them (2026-11-26). The body's reading is left as
it is; the panel is read here for the posting facts only. Only fields a posting is asked
about are kept: a contact's name, phone or e-mail never is.
"""

import re
from dataclasses import dataclass

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, PageSnapshot, walk

_FIELDS = {
    "pay": re.compile(r"^(?:salary|pay|compensation|wage|salary range|pay range|base pay)$", re.I),
    "grade": re.compile(r"^(?:pay scale (?:&|and) grade|grade|pay grade|series and grade)$", re.I),
    "dates": re.compile(
        r"^(?:open (?:&|and) closing dates|closing date|application deadline|apply by|deadline)$",
        re.I,
    ),
    "place": re.compile(r"^(?:locations?|duty locations?|work location)$", re.I),
    "type": re.compile(r"^(?:work schedule|job type|employment type|appointment type)$", re.I),
    "remote": re.compile(r"^(?:remote job|remote|telework eligible|telework)$", re.I),
}
# "GS 15 Promotion potential 15 Learn more about pay scale and grade" is "GS 15".
_GRADE_TAIL = re.compile(r"\s+(?:promotion potential|learn more)\b.*$", re.I)
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_MIN_FIELDS = 2


@dataclass(frozen=True, slots=True)
class Field:
    kind: str  # pay, grade, dates, place, type, remote
    label: str  # the page's own label ("Salary", "Work schedule")
    value: str


@dataclass(frozen=True, slots=True)
class Panel:
    name: str  # the heading above the panel ("Overview"), or ""
    fields: tuple[Field, ...]


def _text(node: Node) -> str:
    return " ".join(text_content(node).split())


def _pairs(dl: Node, drawn: bool) -> list[Field]:
    found: list[Field] = []
    label = ""
    for child in dl.children:
        if drawn and child.rect is None:
            continue
        if child.tag == "dt":
            label = _text(child).rstrip(":")
        elif child.tag == "dd" and label:
            kind = next((k for k, rule in _FIELDS.items() if rule.match(label)), "")
            value = _text(child)
            if kind == "grade":
                value = _GRADE_TAIL.sub("", value)
            if kind and value:
                found.append(Field(kind, label, value[:200]))
            label = ""
    return found


def _heading_before(root: Node, target: Node) -> str:
    """The last heading met before the panel, in page order."""
    last = ""
    for node in walk(root):
        if node is target:
            return last
        if node.tag in _HEADINGS:
            last = _text(node)
    return last


def overview_panel(snapshot: PageSnapshot) -> Panel | None:
    """The page's first drawn group of `<dl>`s holding at least two posting fields.

    usajobs.gov writes each field as its own `<dl>`, all children of one container.
    """
    drawn = any(n.rect is not None for n in walk(snapshot.root))
    for node in walk(snapshot.root):
        lists = [c for c in node.children if c.tag == "dl" and (not drawn or c.rect is not None)]
        if not lists:
            continue
        fields = [f for dl in lists for f in _pairs(dl, drawn)]
        if len({f.kind for f in fields}) >= _MIN_FIELDS:
            return Panel(_heading_before(snapshot.root, lists[0]), tuple(fields))
    return None
