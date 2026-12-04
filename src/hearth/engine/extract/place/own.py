"""Withhold the reader's own place from a shop's product, listing and search pages.

A shop answers pickup, stock and delivery for a store or ZIP it chose: from the network
address on the public route, from the account's saved place through the user's browser. That
place says where the reader is, and a reply goes into an agent's context, its queries and its
files, so it is replaced by a neutral marker before anything reads the page; the words around
it stay ("Pickup at [the reader's own store is withheld] · Ready tomorrow").

Recognised by the page's structure first: a store or location widget marked in its ids,
classes, data test ids or aria-label (`places` in identity.toml and in shops.toml) shows
the place with no lead, so a place-shaped piece of its text is replaced. Then by the words of
a line anywhere on such a page: "Pickup at", "Only 2 left at", "Ship to", "Your store"
followed by a place (own_place_words.py). Labels that name the place are dropped. Pages that
are not a catalog shop's product, listing or search page are never touched: a store locator,
an article naming a city, a venue, a listing's address or a job's location stay.
"""

from dataclasses import dataclass, replace
from functools import lru_cache

from hearth.config.connected_browser.catalog import (
    place_listing,
    place_markers,
    public_listing,
    public_product,
    public_shop,
)
from hearth.config.connected_browser.identity_markers import generic_markers
from hearth.engine.extract.place.own_words import (
    OWN_PLACE,
    OWN_STORE,
    SAVED_PLACE,
    Kind,
    Span,
    place_label,
    statements,
    widget_places,
)
from hearth.engine.extract.widgets import (
    HEADINGS,
    LABELS,
    REGIONS,
    Index,
    Texts,
    clean,
    index,
    marked,
    worded,
)
from hearth.engine.snapshot.page import Node

WARNING = "own_place_withheld"
_SKIPPED = frozenset(("head", "script", "style", "template", "noscript"))
_NEVER = frozenset(("html", "body", "main"))


@dataclass(frozen=True)
class _Rules:
    shop: Index
    generic: Index
    options: frozenset[str]
    place: str  # the marker for a delivery place


@dataclass(frozen=True)
class _Where:
    widget: bool = False  # inside a store or location widget
    heading: bool = False


def own_place_page(url: str) -> bool:
    """A catalog shop's product, listing or search page: where a page states the reader's place."""
    layout = public_shop(url)
    return layout is not None and (
        public_product(url, layout) or public_listing(url, layout) or place_listing(url, layout)
    )


@lru_cache(maxsize=32)
def _rules(layout: str | None, saved: bool) -> _Rules:
    markers = generic_markers()
    return _Rules(
        index(place_markers(layout) if layout else ()),
        index(markers.places),
        frozenset(markers.options),
        SAVED_PLACE if saved else OWN_PLACE,
    )


def _marker(span: Span, rules: _Rules) -> str:
    return OWN_STORE if span.kind is Kind.STORE else rules.place


def _edited(text: str, start: int, spans: tuple[Span, ...], rules: _Rules) -> str:
    """`text`, which starts at `start` in its line, with each place inside it replaced."""
    out, at, end = [], 0, start + len(text)
    for span in spans:
        if span.end <= start or span.start >= end:
            continue
        local_start, local_end = max(span.start - start, 0), min(span.end, end) - start
        out.append(text[at:local_start])
        if span.start >= start:
            out.append(_marker(span, rules))
        at = local_end
    out.append(text[at:])
    return "".join(out)


def _padded(raw: str, text: str) -> str:
    # Keep the spaces around a text node: inline neighbours rely on them.
    stripped = raw.strip()
    if not stripped:
        return raw
    return raw[: raw.index(stripped[0])] + text + raw[len(raw.rstrip()) :]


def _rewrite(line: Node, spans: tuple[Span, ...], rules: _Rules) -> Node:
    """The line with each place replaced; text nodes keep their places and boxes."""
    cursor = [0]  # offset in the line's text: its text nodes joined by single spaces

    def visit(node: Node) -> Node:
        if node.tag == "#text":
            text = clean(node.text)
            if not text:
                return node
            start = cursor[0]
            cursor[0] = start + len(text) + 1
            edited = _edited(text, start, spans, rules)
            return node if edited == text else replace(node, text=_padded(node.text, edited))
        children = tuple(visit(child) for child in node.children)
        if all(a is b for a, b in zip(children, node.children, strict=True)):
            return node
        return replace(node, children=children)

    return visit(line)


def _unlabelled(node: Node) -> tuple[Node, int]:
    named = [k for k in LABELS if k in node.attrs and place_label(node.attrs[k])]
    if not named:
        return node, 0
    return replace(node, attrs={k: v for k, v in node.attrs.items() if k not in named}), len(named)


def _without_labels(node: Node) -> tuple[Node, int]:
    if node.tag == "#text":
        return node, 0
    pairs = [_without_labels(child) for child in node.children]
    count = sum(n for _, n in pairs)
    labelled, named = _unlabelled(node)
    if not count and labelled is node:
        return node, 0
    return replace(labelled, children=tuple(c for c, _ in pairs)), count + named


def _line(node: Node, where: _Where, rules: _Rules, texts: Texts) -> tuple[Node, int] | None:
    """A line stating a place, rewritten; (node, 0) for a sentence; None to read its parts."""
    text = texts.text(node) or ""
    spans = statements(text) or (widget_places(text) if where.widget else ())
    if spans:
        rewritten, labels = _without_labels(_rewrite(node, spans, rules))
        return rewritten, len(spans) + labels
    if node.tag == "#text" or (worded(node) and not where.widget):
        return _without_labels(node)  # a sentence, read whole
    return None


def _widget(node: Node, where: _Where, rules: _Rules, texts: Texts) -> bool:
    if where.widget or where.heading or node.tag in _NEVER:
        return where.widget
    if marked(node, rules.shop, rules.options):
        return True
    return (
        node.tag not in REGIONS
        and texts.text(node) is not None
        and marked(node, rules.generic, rules.options)
    )


def _visit(node: Node, where: _Where, rules: _Rules, texts: Texts) -> tuple[Node, int]:
    if node.tag in _SKIPPED:
        return node, 0
    inner = _Where(
        widget=_widget(node, where, rules, texts),
        heading=where.heading or node.tag in HEADINGS,
    )
    if (
        not inner.heading
        and texts.line(node)
        and (found := _line(node, inner, rules, texts)) is not None
    ):
        return found
    if node.tag == "#text":
        return node, 0
    pairs = [_visit(child, inner, rules, texts) for child in node.children]
    count = sum(n for _, n in pairs)
    labelled, named = _unlabelled(node)
    if not count and labelled is node:
        return node, 0
    return replace(labelled, children=tuple(c for c, _ in pairs)), count + named


def withhold_own_place(root: Node, url: str, *, saved: bool = False) -> tuple[Node, int]:
    """The page with the reader's own store and place replaced by markers, and how many.

    `saved`: the page was read through the user's browser, so a delivery place is the
    account's saved one and keeps that read's marker.
    """
    if not own_place_page(url):
        return root, 0
    return _visit(root, _Where(), _rules(public_shop(url), saved), Texts())


def withhold_text(text: str) -> str:
    """A short field's text ("Pickup at Springfield Mall") with its place replaced."""
    rules = _rules(None, False)
    return _edited(text, 0, statements(text), rules)
