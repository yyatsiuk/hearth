"""Where one asked rent or price stands among comparable listings.

Comparable means a unit's own price (a building's starting price is not one unit's), the
same bedrooms, inside the place, baths within one, and square feet within 25% when both
state them. Under eight comparables the answer is rough.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median, quantiles

from hearth.offers.cars.contracts import Row
from hearth.offers.homes.analysis import number, per_sqft, price, span, text
from hearth.offers.homes.contracts import Home

ROUGH_BELOW = 8
NEAREST = 5
_SIZE_SPREAD = Decimal("0.25")


@dataclass(frozen=True)
class Subject:
    beds: int
    price: Decimal | None = None
    baths: Decimal | None = None
    sqft: int | None = None
    key: str | None = None  # the subject's own listing, never its own comparable


@dataclass(frozen=True)
class Standing:
    comparables: tuple[Row, ...]
    left_out: dict[str, int] = field(default_factory=dict)
    median: Decimal | None = None
    low: Decimal | None = None  # the middle half
    high: Decimal | None = None
    cheapest: Decimal | None = None
    position: str | None = None
    rate: Decimal | None = None  # the subject's price per square foot
    median_rate: Decimal | None = None
    rated: int = 0

    @property
    def rough(self) -> bool:
        return len(self.comparables) < ROUGH_BELOW


def _unit_offer(home: Home, beds: int) -> Row | None:
    units = [
        row
        for row in home.offers
        if text(row, "price_basis") == "unit"
        and price(row) is not None
        and span(row, "beds") == (Decimal(beds), Decimal(beds))
    ]
    return min(units, key=lambda row: price(row) or 0, default=None)


def _baths_fit(subject: Subject, row: Row) -> bool | None:
    if subject.baths is None:
        return True
    found = span(row, "baths")
    if found is None:
        return None
    return found[0] - 1 <= subject.baths <= found[1] + 1


def _size_fit(subject: Subject, row: Row) -> bool:
    found = span(row, "sqft")
    if subject.sqft is None or found is None:
        return True  # square feet count only when both state them
    lowest, highest = subject.sqft * (1 - _SIZE_SPREAD), subject.sqft * (1 + _SIZE_SPREAD)
    return found[1] >= lowest and found[0] <= highest


def comparables(subject: Subject, homes: tuple[Home, ...]) -> tuple[list[Row], dict[str, int]]:
    """The unit offers that compare, and how many homes were left out and why."""
    kept: list[Row] = []
    left: dict[str, int] = {}
    for home in homes:
        if home.status != "in" or subject.key in {home.key, *(row.key for row in home.offers)}:
            continue
        row = _unit_offer(home, subject.beds)
        reason = None
        if row is None:
            reason = "building starting prices"
        elif (fits := _baths_fit(subject, row)) is None:
            reason = "without baths"
        elif not fits:
            reason = "baths more than one apart"
        elif not _size_fit(subject, row):
            reason = "size more than 25% apart"
        if reason:
            left[reason] = left.get(reason, 0) + 1
        elif row is not None:
            kept.append(row)
    return kept, left


def _position(asked: Decimal, low: Decimal, high: Decimal) -> str:
    if asked < low:
        return "below the typical range"
    return "above the typical range" if asked > high else "within the typical range"


def standing(subject: Subject, homes: tuple[Home, ...]) -> Standing:
    """Count, median, middle half and cheapest of the comparables, and where the ask stands."""
    rows, left = comparables(subject, homes)
    prices = sorted(p for row in rows if (p := price(row)) is not None)
    if not prices:
        return Standing(comparables=(), left_out=left)
    low = high = prices[0]
    if len(prices) > 1:
        low, _, high = (Decimal(str(v)) for v in quantiles(prices, n=4, method="inclusive"))
    rates = [rate for row in rows if (rate := per_sqft(row)) is not None]
    asked = subject.price
    return Standing(
        comparables=tuple(rows),
        left_out=left,
        median=Decimal(str(median(prices))),
        low=low,
        high=high,
        cheapest=prices[0],
        position=_position(asked, low, high) if asked is not None else None,
        rate=(asked / subject.sqft).quantize(Decimal("0.01")) if asked and subject.sqft else None,
        median_rate=Decimal(str(median(rates))) if rates else None,
        rated=len(rates),
    )


def nearest(subject: Subject, rows: list[Row] | tuple[Row, ...], count: int = NEAREST) -> list[Row]:
    """The comparables most like the subject: size first, then baths, then price."""

    def distance(row: Row) -> tuple[Decimal, Decimal, Decimal]:
        size = span(row, "sqft")
        apart = (
            abs((size[0] + size[1]) / 2 - subject.sqft) / subject.sqft
            if size is not None and subject.sqft
            else Decimal(1)
        )
        baths = number(row, "baths")
        bath_gap = abs(baths - subject.baths) if baths is not None and subject.baths else Decimal(0)
        amount = price(row) or Decimal(0)
        return apart, bath_gap, abs(amount - subject.price) if subject.price else amount

    return sorted(rows, key=distance)[:count]
