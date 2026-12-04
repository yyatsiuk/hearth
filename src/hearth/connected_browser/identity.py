"""Withhold the account holder's identity and saved location from a connected-browser read.

The page arrives rendered as the signed-in user sees it. This runs on the decoded snapshot
before anything else reads it: redaction, the visitor-check review, the distiller, the
product and card parsers, and so the reply, an `-o` file and the logs. Both ways in, always:
an element whose id, class, data test id or aria-label marks an account or location widget
(`identity.toml`, and per shop `shops.toml`), and a widget line in the words of one
(`identity_words.py`). A saved delivery place becomes one neutral marker where a delivery
promise needs it and is dropped in the page header; everything else is dropped. Then, on a
shop's product, listing or search page, the store or place the shop chose for the account is
replaced where a line or widget states it, with the words around it kept
(`engine/extract/place/own.py`, the same rule the public reader applies).
"""

import re
from dataclasses import dataclass, replace

from hearth.config.connected_browser.catalog import identity_markers, place_markers, public_shop
from hearth.config.connected_browser.identity_markers import generic_markers
from hearth.connected_browser.identity_words import Kind, classify, identifying_attribute
from hearth.engine.extract.place.own import withhold_own_place
from hearth.engine.extract.place.own_words import SAVED_PLACE
from hearth.engine.extract.widgets import (
    HEADINGS,
    LABELS,
    REGIONS,
    Index,
    Texts,
    first_text,
    index,
    marked,
    values,
    worded,
    words,
)
from hearth.engine.snapshot.page import Node, walk

MARKER = SAVED_PLACE

_SKIPPED = frozenset(("head", "script", "style"))
_NEVER = frozenset(("html", "body", "main"))
_ACCOUNT = frozenset(("account", "profile", "user", "login", "signin"))
_LOCATED = re.compile(r"\b(?:deliver\w*|ship\w*|zip|postal|location)\b|\b\d{5}\b", re.I)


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


def _rules(url: str) -> _Rules:
    markers = generic_markers()
    layout = public_shop(url)
    shop = (*identity_markers(layout), *place_markers(layout)) if layout else ()
    return _Rules(
        index(shop), index((*markers.generic, *markers.places)), frozenset(markers.options)
    )


def _widget(node: Node, where: _Where, rules: _Rules, texts: Texts) -> Node | None:
    """The replacement for a marked account or location widget, or None if unmarked."""
    if node.tag in _NEVER:
        return None
    if not marked(node, rules.shop, rules.options) and (
        node.tag in REGIONS
        or where.heading
        or texts.text(node) is None
        or not marked(node, rules.generic, rules.options)
    ):
        return None
    first = first_text(node)
    if first is None and not any(key in node.attrs for key in LABELS):
        return None  # an empty icon holder: nothing to withhold
    whole = " ".join(n.text for n in walk(node) if n.tag == "#text")
    if first is None or _chrome(node, where) or not _LOCATED.search(whole):
        return Node(tag="span")
    # The first text's box keeps the marker as visible as the widget was.
    return Node(tag="span", rect=first.rect, children=(replace(first, text=MARKER),))


def _line(node: Node, where: _Where, rules: _Rules, texts: Texts) -> Node | None:
    """The replacement for a whole line in an account widget's words, or None."""
    if where.in_line or where.heading or node.tag in HEADINGS or not texts.line(node):
        return None
    match = classify(texts.text(node) or "", rules.options, account_region=where.account)
    if match is None:
        return None
    first = first_text(node)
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


def _enter(node: Node, where: _Where, texts: Texts) -> _Where:
    chrome = _chrome(node, where)
    account = where.account or chrome or any(_ACCOUNT.intersection(words(v)) for v in values(node))
    return _Where(
        chrome=chrome,
        account=account,
        heading=where.heading or node.tag in HEADINGS,
        in_line=where.in_line or (texts.line(node) and worded(node)),
    )


def _labels(node: Node, options: frozenset[str]) -> tuple[Node, int]:
    named = [k for k in LABELS if k in node.attrs and identifying_attribute(node.attrs[k], options)]
    if not named:
        return node, 0
    return replace(node, attrs={k: v for k, v in node.attrs.items() if k not in named}), len(named)


def _visit(node: Node, where: _Where, rules: _Rules, texts: Texts) -> tuple[Node, int]:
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
    """The page without the account's name, e-mail, address, ZIP, card or member number.

    Then, on a shop's product, listing or search page, without the store or place it chose
    for the account (engine/extract/place/own.py), counted with the rest.
    """
    cleaned, withheld = _visit(root, _Where(), _rules(url), Texts())
    cleaned, placed = withhold_own_place(cleaned, url, saved=True)
    return cleaned, withheld + placed
