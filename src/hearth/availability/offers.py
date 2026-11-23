"""Prices stay numeric through filtering, comparison, sorting and truncation."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from hearth.availability.compare import FareKey


@dataclass(frozen=True)
class Offer:
    price: Decimal
    details: str
    tax: str = ""
    key: FareKey | None = None
    carrier: str = ""


def average(total: Decimal, nights: int) -> Decimal:
    return (total / nights).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def at(value: object, *keys: str) -> object:
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value
