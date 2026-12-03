"""One line that sums up the in-bounds homes, as the car "Asks in bounds" line does.

A unit's rent and a building's starting price are different things, so they are counted
apart: the median and middle half are over unit prices; starting prices get a count and
their lowest.
"""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from statistics import median, quantiles

from hearth.offers.homes.analysis import offer, per_sqft, price, span, text
from hearth.offers.homes.contracts import Home, HomeQuery

_FEW = 5  # under this many homes the line gives the count and the cheapest only
_GROUPS = 4


def usd(amount: Decimal | float) -> str:
    return f"${Decimal(str(amount)).quantize(Decimal(1), rounding=ROUND_HALF_UP):,}"


def _spread(prices: list[Decimal]) -> str:
    if len(prices) < _FEW:
        return f"from {usd(min(prices))}"
    low, _, high = quantiles([float(p) for p in prices], n=4, method="inclusive")
    return (
        f"median {usd(median(prices))} · middle half {usd(low)} to {usd(high)}"
        f" · from {usd(min(prices))}"
    )


def _beds_label(beds: tuple[Decimal, Decimal] | None) -> str | None:
    if beds is None or beds[0] != beds[1]:
        return None
    return "studio" if beds[0] == 0 else f"{int(beds[0])} bd"


def _by_beds(items: list[tuple[str | None, Decimal]]) -> str:
    groups: dict[str, list[Decimal]] = defaultdict(list)
    for label, amount in items:
        if label is not None:
            groups[label].append(amount)
    order = sorted(groups, key=lambda key: (key != "studio", key))[:_GROUPS]
    parts = [f"{key} {len(groups[key])} from {usd(min(groups[key]))}" for key in order]
    return " · by beds: " + " · ".join(parts) if parts else ""


def summary_line(q: HomeQuery, homes: tuple[Home, ...]) -> str | None:
    inside = [offer(home.offers, q.beds) for home in homes if home.status == "in"]
    units = [
        (row, p)
        for row in inside
        if (p := price(row)) is not None and text(row, "price_basis") == "unit"
    ]
    starts = [
        p for row in inside if (p := price(row)) is not None and text(row, "price_basis") == "from"
    ]
    if not units and not starts:
        return None
    label = "Rents" if q.kind == "rent" else ("Sold prices" if q.sold else "Asks")
    noun = "unit" if q.kind == "rent" else "home"
    line = f"{label} in bounds"
    if units:
        count = len(units)
        line += f" · {count} {noun}{'s' if count != 1 else ''} · {_spread([p for _, p in units])}"
    if starts:
        many = len(starts) != 1
        # "12 units" beside "37 building starting prices" was misread as 49 homes to rent.
        line += (
            f" · {len(starts)} building{'s advertise' if many else ' advertises'} a starting price"
            f" from {usd(min(starts))}"
            " (a building's lowest advertised price for that size, not an available unit)"
        )
    rates = [rate for row, _ in units if (rate := per_sqft(row)) is not None]
    if q.kind == "sale" and len(rates) >= _FEW:
        line += f" · median {usd(median(rates))}/sqft ({len(rates)} homes)"
    if len(units) >= _FEW:
        line += _by_beds([(_beds_label(span(row, "beds")), p) for row, p in units])
    return line
