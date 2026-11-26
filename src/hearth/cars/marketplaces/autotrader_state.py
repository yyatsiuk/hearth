"""Listing VINs and trims from Autotrader's page state, for cards its JSON-LD leaves out.

Measured 2026-11-26 on the Dallas F-150 results: the JSON-LD named 28 of 37 cards, while the
page's React Server Components payload (``self.__next_f.push``) held the VIN of every card.
The payload is a sequence of ``id:value`` rows: JSON up to a newline, or ``T<hex>,`` text of
that many UTF-8 bytes with no newline after it.
"""

import json
import re
from collections.abc import Iterator

from hearth.cars.marketplaces.addresses import listing_link
from hearth.cars.marketplaces.card_vins import CardFacts
from hearth.cars.marketplaces.trims import title_trim
from hearth.cars.vin import join_vin
from hearth.engine.snapshot import PageSnapshot, text_content, walk

_PUSH = re.compile(r"\s*self\.__next_f\.push\((\[.*\])\)\s*;?\s*", re.S)
_ROW = re.compile(rb"([0-9a-f]{0,8}):(T([0-9a-f]{1,8}),)?")  # hint rows (":HL") have no id
_MAX_DEPTH = 40


def _chunks(snapshot: PageSnapshot) -> Iterator[str]:
    for node in walk(snapshot.root):
        if node.tag != "script" or node.attrs.get("src"):
            continue
        if not (match := _PUSH.fullmatch(text_content(node))):
            continue
        try:
            data = json.loads(match[1])
        except ValueError:
            continue
        if isinstance(data, list) and len(data) == 2 and data[0] == 1 and isinstance(data[1], str):
            yield data[1]


def _rows(payload: bytes) -> Iterator[bytes]:
    position = 0
    while match := _ROW.match(payload, position):
        if match[2]:
            position = match.end() + int(match[3], 16)  # a text row; nothing to read in it
            continue
        end = payload.find(b"\n", match.end())
        end = len(payload) if end < 0 else end
        yield payload[match.end() : end]
        position = end + 1


def _listings(value: object, depth: int = 0) -> Iterator[tuple[int, str, object]]:
    if depth > _MAX_DEPTH:
        return
    if isinstance(value, dict):
        listing, vin = value.get("id"), value.get("vin")
        if type(listing) is int and isinstance(vin, str):
            trim = value.get("trim")
            yield listing, vin, trim.get("name") if isinstance(trim, dict) else None
        for item in value.values():
            yield from _listings(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _listings(item, depth + 1)


def _one[T](values: set[T | None]) -> T | None:
    return next(iter(values)) if len(values) == 1 else None


def state_cards(snapshot: PageSnapshot, base: str) -> CardFacts:
    """VIN and trim per listing link; two VINs, a bad check digit or two trims give none."""
    payload = "".join(_chunks(snapshot)).encode()
    vins: dict[int, set[str | None]] = {}
    trims: dict[int, set[str | None]] = {}
    for row in _rows(payload):
        try:
            value = json.loads(row)
        except ValueError:
            continue
        for listing, vin, trim in _listings(value):
            vins.setdefault(listing, set()).add(join_vin(vin))
            named = title_trim(trim) if isinstance(trim, str) else None
            trims.setdefault(listing, set()).add(named)
    found_vins: list[tuple[str, str]] = []
    found_trims: list[tuple[str, str]] = []
    for listing, seen in vins.items():
        link = listing_link("autotrader", f"/cars-for-sale/vehicle/{listing}", base)
        if link is None:
            continue
        if checked := _one(seen):
            found_vins.append((link.url, checked))
        if label := _one(trims[listing]):
            found_trims.append((link.url, label))
    return CardFacts(tuple(found_vins), tuple(found_trims))
