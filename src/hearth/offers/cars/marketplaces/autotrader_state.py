"""Listing VINs and trims from Autotrader's page state, for cards its JSON-LD leaves out.

Measured 2026-11-26 on the Dallas F-150 results: the JSON-LD named 28 of 37 cards, while the
page's React Server Components payload (``self.__next_f.push``) held the VIN of every card.
The payload is a sequence of ``id:value`` rows: JSON up to a newline, or ``T<hex>,`` text of
that many UTF-8 bytes with no newline after it.
"""

from collections.abc import Iterator

from hearth.engine.extract.react_stream import records
from hearth.engine.snapshot.page import PageSnapshot
from hearth.offers.cars.marketplaces.addresses import listing_link
from hearth.offers.cars.marketplaces.card_vins import CardFacts
from hearth.offers.cars.marketplaces.trims import title_trim
from hearth.offers.cars.vin import join_vin

_MAX_DEPTH = 40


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
    vins: dict[int, set[str | None]] = {}
    trims: dict[int, set[str | None]] = {}
    for _, value in records(snapshot.root, include_frames=True):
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
