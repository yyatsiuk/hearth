"""What a place page's own text says about its hours, closures, phone and ratings.

Read from the whole page as the browser drew it, footer included, because sites put
hours and phone there: statebirdsf.com's "HOURS", "UPCOMING CLOSURES" and its phone link
are only in the footer, which the reading leaves out as site chrome (2026-11-26). Lines
keep their nearest heading, which says what they are about.
"""

import re
from dataclasses import dataclass

from hearth.engine.snapshot.model import Node, PageSnapshot, walk

_SKIP = frozenset(
    {"script", "style", "noscript", "template", "svg", "head", "select", "option", "button"}
)
_BREAKS = frozenset(
    [
        "p",
        "div",
        "section",
        "article",
        "main",
        "header",
        "footer",
        "nav",
        "aside",
        "li",
        "ul",
        "ol",
        "dl",
        "dt",
        "dd",
        "table",
        "tr",
        "td",
        "th",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "br",
        "form",
        "figure",
        "figcaption",
        "blockquote",
        "address",
    ]
)
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_LINE_CHARS = 160


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    heading: bool
    section: str  # the nearest heading above, or ""


def _drawn(snapshot: PageSnapshot) -> bool:
    return any(n.rect is not None for n in walk(snapshot.root))


class _Lines:
    def __init__(self, drawn: bool) -> None:
        self.drawn = drawn
        self.lines: list[Line] = []
        self.parts: list[str] = []
        self.in_heading = 0
        self.section = ""

    def flush(self) -> None:
        text = " ".join(" ".join(self.parts).split())
        self.parts = []
        if not text:
            return
        heading = self.in_heading > 0
        if heading:
            self.section = text
        self.lines.append(Line(text, heading, self.section))

    def visit(self, node: Node) -> None:
        if node.tag == "#text":
            if not self.drawn or node.rect is not None:
                self.parts.append(node.text)
            return
        hidden = node.styles.get("display") == "none" or node.styles.get("visibility") == "hidden"
        if node.tag in _SKIP or hidden or node.frame_url:
            return
        block = node.tag in _BREAKS
        if block:
            self.flush()
        self.in_heading += node.tag in _HEADINGS
        for child in node.children:
            self.visit(child)
        if block:
            self.flush()  # before leaving a heading, so its line is marked as one
        self.in_heading -= node.tag in _HEADINGS


def page_lines(snapshot: PageSnapshot) -> tuple[Line, ...]:
    """The page's drawn text, one entry per line, each with its heading."""
    reader = _Lines(_drawn(snapshot))
    reader.visit(snapshot.root)
    reader.flush()
    return tuple(line for line in reader.lines if len(line.text) <= 2000)


_HOURS_LABEL = re.compile(
    r"^(?:(?:opening|business|store|office|our|regular|restaurant|dining|kitchen)\s+)?"
    r"hours(?:\s+of\s+operation)?\s*:?$",
    re.I,
)
_HOURS_LINE = re.compile(
    r"\b(?:mon|tue|wed|thu|fri|sat|sun|daily|every ?day|weekdays?|weekends?)[a-z]*\b.*"
    r"(?:\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|\d{1,2}:\d{2}|closed|24 hours)",
    re.I,
)


def written_hours(lines: tuple[Line, ...]) -> str:
    """The lines under the page's own "Hours" heading, as written, joined."""
    for i, line in enumerate(lines):
        if not (line.heading and _HOURS_LABEL.match(line.text)):
            continue
        found = []
        for later in lines[i + 1 : i + 12]:
            if later.heading:
                break
            if len(later.text) <= _LINE_CHARS and _HOURS_LINE.search(later.text):
                found.append(later.text)
        if found:
            return " · ".join(dict.fromkeys(found))
    return ""


_TEL_DIGITS = re.compile(r"\d")


def link_phone(snapshot: PageSnapshot) -> str:
    """The number of the page's tel: links when they all name one number, else ""."""
    numbers: dict[str, str] = {}
    drawn = _drawn(snapshot)
    for node in walk(snapshot.root):
        href = node.attrs.get("href", "")
        if node.tag != "a" or href[:4].lower() != "tel:" or (drawn and node.rect is None):
            continue
        digits = "".join(_TEL_DIGITS.findall(href))[-10:]
        label = " ".join("".join(n.text for n in walk(node) if n.tag == "#text").split())
        shown = label if digits and digits in "".join(_TEL_DIGITS.findall(label)) else href[4:]
        if len(digits) >= 7:
            numbers.setdefault(digits, shown)
    return next(iter(numbers.values())) if len(numbers) == 1 else ""


_STATUS = re.compile(
    r"^(?:this (?:business|place|location|store|restaurant|office) is )?"
    r"(?:temporarily|permanently) closed\.?$",
    re.I,
)


def stated_status(lines: tuple[Line, ...]) -> str:
    """A line saying the place is temporarily or permanently closed, as the page writes it."""
    return next((line.text for line in lines if _STATUS.match(line.text)), "")


_SITES = (
    r"yelp|google|angi|angie'?s list|facebook|tripadvisor|bbb|homeadvisor|birdeye|trustpilot|"
    r"houzz|thumbtack|nextdoor|opentable|zocdoc|healthgrades|foursquare"
)
_SITE = re.compile(rf"\b(?:{_SITES})\b", re.I)
_FIGURE = re.compile(
    r"(?<![\d.])[1-5](?:\.\d{1,2})?\s*(?:\(\s*\d[\d,]*\s*\)|/\s*5\b|out of 5|stars?\b)", re.I
)


def per_site_ratings(lines: tuple[Line, ...]) -> bool:
    """Whether the page's text gives a rating figure for a named review site."""
    for i, line in enumerate(lines):
        if not _SITE.search(line.text) or len(line.text) > _LINE_CHARS:
            continue
        near = " ".join(later.text for later in lines[i : i + 3])
        if _FIGURE.search(near):
            return True
    return False
