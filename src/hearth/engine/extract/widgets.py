"""Widgets in a snapshot: marker words in an element's names, and each node's short text.

Shared by the connected-browser identity pass (`connected_browser/identity.py`) and the reader's
own-place pass (`engine/extract/place/own.py`). A marker is a run of words matched, in order, in an
element's id, a class, a data test id or its aria-label, after camelCase and punctuation are
split into lower-case words: "account menu" matches `account-menu` and `AccountMenu`.
"""

import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from functools import lru_cache
from types import MappingProxyType

from hearth.engine.snapshot.page import Node, walk

DATA_KEYS = frozenset(
    [
        "data-testid",
        "data-test",
        "data-test-id",
        "data-automation-id",
        "data-component",
        "data-cy",
        "data-qa",
        "data-feature-name",
        "data-module-type",
        "data-dca-ctx",
    ]
)
# Text runs. A button is its own control: Home Depot's header is three buttons in a row.
INLINE = frozenset(
    [
        "#text",
        "a",
        "abbr",
        "b",
        "bdi",
        "bdo",
        "cite",
        "code",
        "data",
        "em",
        "font",
        "i",
        "img",
        "kbd",
        "label",
        "mark",
        "q",
        "s",
        "samp",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "svg",
        "time",
        "u",
        "var",
        "wbr",
    ]
)
HEADINGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6"))
# Ids on these are slugs of their text ("ship-to-production"); only a shop's own markers apply.
REGIONS = HEADINGS | {"article", "section", "form"}
LABELS = ("aria-label", "title", "alt")
# A generic marker on something bigger than this is a page region, not a widget.
WIDGET_LIMIT = 200
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

type Marker = tuple[str, ...]
type Index = Mapping[str, tuple[Marker, ...]]


def clean(text: str) -> str:
    # Shops pad ZIPs with zero-width joiners; split() also takes no-break spaces apart.
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Cf").split())


@lru_cache(maxsize=8192)
def words(value: str) -> Marker:
    return tuple(w.lower() for w in re.split(r"[^A-Za-z0-9]+", _CAMEL.sub(" ", value)) if w)


def index(markers: Iterable[str]) -> Index:
    found: dict[str, tuple[Marker, ...]] = {}
    for marker in (words(m) for m in markers):
        if marker:
            found[marker[0]] = (*found.get(marker[0], ()), marker)
    return MappingProxyType(found)


class Texts:
    """Each node's whole text, read once (None past a widget's size), and whether it is a line."""

    def __init__(self) -> None:
        self._memo: dict[int, tuple[str | None, bool]] = {}

    def get(self, node: Node) -> tuple[str | None, bool]:
        key = id(node)
        if key not in self._memo:
            self._memo[key] = self._read(node)
        return self._memo[key]

    def text(self, node: Node) -> str | None:
        return self.get(node)[0]

    def line(self, node: Node) -> bool:
        # Only inline content below: the element reads as one line of text.
        return self.get(node)[1]

    def _read(self, node: Node) -> tuple[str | None, bool]:
        if node.tag == "#text":
            return clean(node.text), True
        parts: list[str] = []
        line, long = True, False
        for child in node.children:
            text, child_line = self.get(child)
            line = line and child.tag in INLINE and child_line
            long = long or text is None
            if text and not long:
                parts.append(text)
        joined = " ".join(parts)
        return (None if long or len(joined) > WIDGET_LIMIT else joined), line


def values(node: Node) -> Iterator[str]:
    attrs = node.attrs
    if "id" in attrs:
        yield attrs["id"]
    yield from attrs.get("class", "").split()
    if "aria-label" in attrs:
        yield attrs["aria-label"]
    yield from (value for key, value in attrs.items() if key in DATA_KEYS)


def marked(node: Node, markers: Index, options: frozenset[str]) -> bool:
    """Whether a marker's words run in one of the node's names, not followed by an option."""
    for value in values(node):
        tokens = words(value)
        for start, token in enumerate(tokens):
            for marker in markers.get(token, ()):
                end = start + len(marker)
                if tokens[start:end] == marker and (
                    end >= len(tokens) or tokens[end] not in options
                ):
                    return True
    return False


def first_text(node: Node) -> Node | None:
    return next((n for n in walk(node) if n.tag == "#text" and n.text.strip()), None)


def worded(node: Node) -> bool:
    # A line with words of its own is a sentence: its links and spans are parts of it. A line
    # of only elements ("Hello, Jordan" then "Orders") is a row of widgets, each read alone.
    return any(c.tag == "#text" and c.text.strip() for c in node.children)
