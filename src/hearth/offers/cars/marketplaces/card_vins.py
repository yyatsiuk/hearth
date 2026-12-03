"""VINs an aggregator's card carries in its attributes but never prints.

AutoTempest's card text has no VIN, but each card's Share button calls
``window.AT.shareListing(`cv`, `<VIN>`, ...)`` and many cards also hold a duplicates drawer
with ``data-vin``. Measured 2026-11-26 on the Dallas F-150 results: 164 of 164 cards had the
share call and 81 the drawer. The decoded snapshot keeps both attributes.
"""

import re
from collections.abc import Iterator
from typing import NamedTuple

from hearth.engine.snapshot.model import Node, PageSnapshot, walk
from hearth.models import Document
from hearth.offers.cars.marketplaces.addresses import listing_link
from hearth.offers.cars.vin import join_vin

_SHARE = re.compile(r"shareListing\(\s*`[a-z]{1,12}`\s*,\s*`([^`]{1,40})`")
# The partner publishers whose listing addresses AutoTempest cards link to.
_PARTNERS = ("carvana", "cars_com", "autotrader", "truecar", "autolist", "cargurus")


class CardFacts(NamedTuple):
    """Per-card values the Markdown drops, as (listing link, value) pairs."""

    vins: tuple[tuple[str, str], ...] = ()
    trims: tuple[tuple[str, str], ...] = ()


class CardVinDocument(Document):
    """A results page plus the VIN (and trim) each card carries outside its text."""

    card_vins: tuple[tuple[str, str], ...] = ()
    card_trims: tuple[tuple[str, str], ...] = ()


def _card_nodes(root: Node) -> Iterator[Node]:
    for node in walk(root):
        if node.tag == "section" and "data-listing-id" in node.attrs:
            yield node


def _card_vin(card: Node, base: str) -> tuple[str, str] | None:
    raw: set[str] = set()
    links: set[str] = set()
    for node in walk(card):
        raw.update(m[1].strip().upper() for m in _SHARE.finditer(node.attrs.get("onclick", "")))
        if vin := node.attrs.get("data-vin"):
            raw.add(vin.strip().upper())
        if node.tag == "a" and (href := node.attrs.get("href")):
            links.update(found.url for key in _PARTNERS if (found := listing_link(key, href, base)))
    # One card, one link and one VIN that passes its check digit; anything else is ambiguous.
    if len(raw) != 1 or len(links) != 1 or (vin := join_vin(next(iter(raw)))) is None:
        return None
    return links.pop(), vin


def card_vins(snapshot: PageSnapshot, base: str) -> tuple[tuple[str, str], ...]:
    found: dict[str, set[str]] = {}
    for card in _card_nodes(snapshot.root):
        if pair := _card_vin(card, base):
            found.setdefault(pair[0], set()).add(pair[1])
    return tuple((link, vins.pop()) for link, vins in found.items() if len(vins) == 1)


def with_card_vins(doc: Document, snapshot: PageSnapshot) -> Document:
    pairs = card_vins(snapshot, doc.final_url)
    if not pairs:
        return doc
    return CardVinDocument(**doc.model_dump(), card_vins=pairs)


def by_link(doc: Document) -> CardFacts:
    if isinstance(doc, CardVinDocument):
        return CardFacts(doc.card_vins, doc.card_trims)
    return CardFacts()
