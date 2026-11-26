"""Withhold the account holder's identity and saved location from an owner-browser read.

The page arrives rendered as the signed-in owner sees it. This runs on the decoded snapshot
before anything else reads it: redaction, the visitor-check review, the distiller, the
product and card parsers, and so the reply, an `-o` file and the logs. Both ways in, always:
an element whose id, class, data test id or aria-label marks an account or location widget
(`identity.toml`, and per shop `shops.toml`), and a widget line in the words of one
(`identity_words.py`). A saved delivery place becomes one neutral marker where a delivery
promise needs it and is dropped in the page header; everything else is dropped.
"""

import re
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache, lru_cache
from pathlib import Path
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict

from hearth.connected_browser.catalog import identity_markers, public_shop
from hearth.connected_browser.identity_words import Kind, classify, clean, identifying_attribute
from hearth.engine.snapshot import Node, walk

MARKER = "[the account's saved delivery location is withheld]"

_DATA_KEYS = frozenset(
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
_INLINE = frozenset(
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
_HEADINGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6"))
_SKIPPED = frozenset(("head", "script", "style"))
_NEVER = frozenset(("html", "body", "main"))
# Ids on these are slugs of their text ("ship-to-production"); only a shop's own markers apply.
_REGIONS = _HEADINGS | {"article", "section", "form"}
_ACCOUNT = frozenset(("account", "profile", "user", "login", "signin"))
_LABELS = ("aria-label", "title", "alt")
# A generic marker on something bigger than this is a page region, not a widget.
_WIDGET_LIMIT = 200
_LOCATED = re.compile(r"\b(?:deliver\w*|ship\w*|zip|postal|location)\b|\b\d{5}\b", re.I)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

type Marker = tuple[str, ...]
type Index = Mapping[str, tuple[Marker, ...]]


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    generic: tuple[str, ...]
    options: tuple[str, ...]


@dataclass(frozen=True)
class _Rules:
    shop: Index
    generic: Index
    options: frozenset[str]


@dataclass(frozen=True)
class _Where:
    chrome: bool = False  # inside the page header or navigation
    account: bool = False  # inside the header or an account region: e-mail lines go
    heading: bool = False
    in_line: bool = False  # inside a sentence already read as a whole


@lru_cache(maxsize=8192)
def words(value: str) -> Marker:
    return tuple(w.lower() for w in re.split(r"[^A-Za-z0-9]+", _CAMEL.sub(" ", value)) if w)


def _index(markers: Iterable[str]) -> Index:
    index: dict[str, tuple[Marker, ...]] = {}
    for marker in (words(m) for m in markers):
        if marker:
            index[marker[0]] = (*index.get(marker[0], ()), marker)
    return MappingProxyType(index)


@cache
def _generic() -> tuple[Index, frozenset[str]]:
    raw = Path(__file__).with_name("identity.toml").read_text(encoding="utf-8")
    data = _Data.model_validate(tomllib.loads(raw))
    return _index(data.generic), frozenset(data.options)


def _rules(url: str) -> _Rules:
    generic, options = _generic()
    layout = public_shop(url)
    return _Rules(_index(identity_markers(layout) if layout else ()), generic, options)


class _Texts:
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
            line = line and child.tag in _INLINE and child_line
            long = long or text is None
            if text and not long:
                parts.append(text)
        joined = " ".join(parts)
        return (None if long or len(joined) > _WIDGET_LIMIT else joined), line


def _values(node: Node) -> Iterator[str]:
    attrs = node.attrs
    if "id" in attrs:
        yield attrs["id"]
    yield from attrs.get("class", "").split()
    if "aria-label" in attrs:
        yield attrs["aria-label"]
    yield from (value for key, value in attrs.items() if key in _DATA_KEYS)


def _marked(node: Node, index: Index, options: frozenset[str]) -> bool:
    for value in _values(node):
        tokens = words(value)
        for start, token in enumerate(tokens):
            for marker in index.get(token, ()):
                end = start + len(marker)
                if tokens[start:end] == marker and (
                    end >= len(tokens) or tokens[end] not in options
                ):
                    return True
    return False


def _first_text(node: Node) -> Node | None:
    return next((n for n in walk(node) if n.tag == "#text" and n.text.strip()), None)


def _widget(node: Node, where: _Where, rules: _Rules, texts: _Texts) -> Node | None:
    """The replacement for a marked account or location widget, or None if unmarked."""
    if node.tag in _NEVER:
        return None
    if not _marked(node, rules.shop, rules.options) and (
        node.tag in _REGIONS
        or where.heading
        or texts.text(node) is None
        or not _marked(node, rules.generic, rules.options)
    ):
        return None
    first = _first_text(node)
    if first is None and not any(key in node.attrs for key in _LABELS):
        return None  # an empty icon holder: nothing to withhold
    whole = " ".join(n.text for n in walk(node) if n.tag == "#text")
    if first is None or _chrome(node, where) or not _LOCATED.search(whole):
        return Node(tag="span")
    # The first text's box keeps the marker as visible as the widget was.
    return Node(tag="span", rect=first.rect, children=(replace(first, text=MARKER),))


def _line(node: Node, where: _Where, rules: _Rules, texts: _Texts) -> Node | None:
    """The replacement for a whole line in an account widget's words, or None."""
    if where.in_line or where.heading or node.tag in _HEADINGS or not texts.line(node):
        return None
    match = classify(texts.text(node) or "", rules.options, account_region=where.account)
    if match is None:
        return None
    first = _first_text(node)
    if match.kind is Kind.IDENTITY or _chrome(node, where) or first is None:
        return Node(tag="span")
    text = replace(first, text=f"{match.lead} {MARKER}")
    return text if node.tag == "#text" else replace(node, children=(text,))


def _chrome(node: Node, where: _Where) -> bool:
    return (
        where.chrome
        or node.tag in {"header", "nav"}
        or node.attrs.get("role") in {"banner", "navigation"}
    )


def _enter(node: Node, where: _Where, texts: _Texts) -> _Where:
    chrome = _chrome(node, where)
    account = where.account or chrome or any(_ACCOUNT.intersection(words(v)) for v in _values(node))
    # A line with words of its own is a sentence: its links and spans are parts of it. A line
    # of only elements ("Hello, Jordan" then "Orders") is a row of widgets, each read alone.
    worded = any(c.tag == "#text" and c.text.strip() for c in node.children)
    return _Where(
        chrome=chrome,
        account=account,
        heading=where.heading or node.tag in _HEADINGS,
        in_line=where.in_line or (texts.line(node) and worded),
    )


def _labels(node: Node, options: frozenset[str]) -> tuple[Node, int]:
    named = [
        k for k in _LABELS if k in node.attrs and identifying_attribute(node.attrs[k], options)
    ]
    if not named:
        return node, 0
    return replace(node, attrs={k: v for k, v in node.attrs.items() if k not in named}), len(named)


def _visit(node: Node, where: _Where, rules: _Rules, texts: _Texts) -> tuple[Node, int]:
    if node.tag in _SKIPPED:
        return node, 0
    if node.tag != "#text" and (widget := _widget(node, where, rules, texts)) is not None:
        return widget, 1
    if (line := _line(node, where, rules, texts)) is not None:
        return line, 1
    if node.tag == "#text":
        return node, 0
    inner = _enter(node, where, texts)
    children: list[Node] = []
    count = 0
    for child in node.children:
        kept, withheld = _visit(child, inner, rules, texts)
        children.append(kept)
        count += withheld
    labelled, named = _labels(node, rules.options)
    if not count and labelled is node:
        return node, 0
    return replace(labelled, children=tuple(children)), count + named


def withhold_identity(root: Node, url: str) -> tuple[Node, int]:
    """The page without the account's name, e-mail, address, ZIP, card or member number."""
    return _visit(root, _Where(), _rules(url), _Texts())
