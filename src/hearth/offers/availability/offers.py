"""Prices stay numeric through filtering, comparison, sorting and truncation."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, NamedTuple

from hearth.offers.availability.compare import FareKey


@dataclass(frozen=True)
class HotelProperty:
    path: str
    name: str


class OfferLink(NamedTuple):
    kind: Literal["Offer page", "Property page", "Search page"]
    url: str


@dataclass(frozen=True)
class Offer:
    price: Decimal
    details: str
    tax: str = ""
    key: FareKey | None = None
    carrier: str = ""
    hotel: HotelProperty | None = None
    # Tracking parameters can vary between two cards for the same quote.
    link: OfferLink | None = field(default=None, compare=False)


def average(total: Decimal, nights: int) -> Decimal:
    return (total / nights).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def at(value: object, *keys: str) -> object:
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


_CHARGE = r"(?:taxes and (?:fees|charges)|taxes|fees)"
_INCLUSION = re.compile(
    rf"(?:(?:includes|including|excludes|excluding) (?:all )?{_CHARGE}"
    rf"|(?:all )?{_CHARGE} (?:included|excluded|not included))"
)


def stated_taxes(labels: Iterable[str]) -> str:
    """An exact price term can cover fees, taxes, or both. A partial label covers only itself."""
    terms = {
        text
        for label in labels
        if _INCLUSION.fullmatch(text := label.strip().casefold().replace(" & ", " and "))
    }
    if len(terms) == 2:
        tax_only = [t for t in terms if "taxes" in t and "fees" not in t and "charges" not in t]
        fee_only = [t for t in terms if "fees" in t and "taxes" not in t]
        if tax_only and fee_only:
            return tax_only[0] + " · " + fee_only[0]
    if len(terms) != 1:
        return "taxes/fees not stated"
    text = terms.pop()
    if "taxes" not in text:
        return text + " · taxes not stated"
    if "fees" not in text and "charges" not in text:
        return text + " · fees not stated"
    return text
