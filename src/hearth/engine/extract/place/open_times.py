"""Open reservation and appointment times that a page writes as a group of buttons.

Resy's venue page (fw-pizzeria-north-beach, 2026-11-26) shows each open table as a button
("11:30 AM" over "Dining room") under "lunch" and "dinner". Buttons are controls and are
dropped, so the reading kept the two headings and none of the 14 times on the page.
"""

import re

from hearth.engine.extract.page_completeness import visible
from hearth.engine.snapshot.page import Node, Rect, walk

# A clock at the start of the label: "11:30 AM", "6pm", "6:30p", or 24-hour "19:30" but not
# a video position such as "1:02:03".
_START = re.compile(
    r"(?:\d{1,2}(?::[0-5]\d)?\s*(?:a\.?m\.?|p\.?m\.?|[ap])|(?:[01]?\d|2[0-3]):[0-5]\d(?!:\d))"
    r"(?=\s|$)",
    re.I,
)
# What may follow the time: a seating area, a service name or a price, not a sentence. BBC
# News writes each video as a button "0:18 Robert Pattinson asked about playing Bond...".
_REST_WORDS = 4
_REST_CHARS = 40
_OPAQUE = {"a", "select", "textarea", "input", "img", "iframe", "video", "audio", "table"}
# A grid of slots laid out as a table keeps its table; its cells can still hold a group.
_TABLE_PARTS = {"table", "thead", "tbody", "tfoot", "tr"}
OPEN_TIME = "data-hearth-open-time"


def _shown(node: Node) -> bool:
    return not (
        "hidden" in node.attrs
        or node.styles.get("display") == "none"
        or node.styles.get("visibility") in {"hidden", "collapse"}
        or node.styles.get("opacity") == "0"
    )


def _words(node: Node) -> str:
    return " ".join(n.text.strip() for n in visible(node) if n.tag == "#text" and n.text.strip())


def open_time(node: Node) -> str:
    """The label of an enabled button that shows an open time, or ""."""
    if node.tag != "button" or not node.rect or not node.rect.width:
        return ""
    if "disabled" in node.attrs or node.attrs.get("aria-disabled", "").lower() == "true":
        return ""
    label = _words(node)
    start = _START.match(label)
    if not start:
        return ""
    rest = label[start.end() :].strip()
    if len(rest) > _REST_CHARS or len(rest.split()) > _REST_WORDS:
        return ""
    return re.sub(r"([$€£¥])\s+(?=\d)", r"\1", label)


def _has_text(node: Node) -> bool:
    return any(n.tag == "#text" and n.text.strip() for n in walk(node))


def _sealed(node: Node) -> bool | None:
    """Whether an element not read for times holds something to read; None: look inside."""
    if not _shown(node):
        # A closed panel's text can still be read, so the block holds more than times.
        return _has_text(node)
    if node.tag == "svg":
        # An icon beside a time is nothing to read; a diagram-sized drawing may be.
        return bool(node.rect and node.rect.width >= 200 and node.rect.height >= 100)
    if node.tag in _OPAQUE:
        return node.rect is not None
    return None


def _times(node: Node) -> tuple[str, ...] | None:
    """The open times a block shows when it shows nothing else to read; None otherwise."""
    if node.tag == "#text":
        return None if node.text.strip() else ()
    if node.tag == "button" and _shown(node):
        label = open_time(node)
        # A control with words ("Notify", "Select") is not an open time.
        return (label,) if label else (None if _words(node) else ())
    readable = _sealed(node)
    if readable is not None:
        return None if readable else ()
    found: list[str] = []
    for child in node.children:
        times = _times(child)
        if times is None:
            return None
        found.extend(times)
    return tuple(found)


def open_time_groups(node: Node, in_link: bool) -> dict[int, tuple[str, ...]]:
    """Children that show only open times, when together they show two or more.

    A lone time button stays a control; a ticket link's time is read by its link.
    """
    if in_link or node.tag in {"a", "button"} | _TABLE_PARTS:
        return {}
    groups: dict[int, tuple[str, ...]] = {}
    for child in node.children:
        if child.tag != "#text" and (times := _times(child)):
            groups[id(child)] = times
    return groups if sum(len(times) for times in groups.values()) >= 2 else {}


def time_items(times: tuple[str, ...], source: Node) -> list[Node]:
    """One list item per open time, placed where its buttons stood."""
    rect = source.rect
    return [
        Node(
            "li",
            attrs={OPEN_TIME: "true"},
            rect=rect,
            children=(Node("#text", text=time, rect=rect),),
        )
        for time in times
    ]


def _union(nodes: list[Node]) -> Rect | None:
    boxes = [n.rect for n in nodes if n.rect]
    if not boxes:
        return None
    x, y = min(b.x for b in boxes), min(b.y for b in boxes)
    return Rect(x, y, max(b.x + b.width for b in boxes) - x, max(b.y + b.height for b in boxes) - y)


def as_lists(node: Node, children: list[Node]) -> list[Node]:
    """Consecutive open times become one list, in page order, where they stood."""
    if node.tag in {"ul", "ol"} or not any(c.attrs.get(OPEN_TIME) for c in children):
        return children
    result: list[Node] = []
    run: list[Node] = []
    for child in children:
        if child.attrs.get(OPEN_TIME):
            run.append(child)
        elif child.tag == "#text" and not child.text.strip() and run:
            continue
        else:
            result.extend(_listed(run))
            run = []
            result.append(child)
    return result + _listed(run)


def _listed(run: list[Node]) -> list[Node]:
    return [Node("ul", rect=_union(run), children=tuple(run))] if run else []
