"""One line that sums up the asking prices a listings search found.

An agent asked "how many, the cheapest of a trim, the typical ask" needed four calls and did
the arithmetic by hand (2026-11-26). The rows reaching this line are already joined into
cars, one row per car; a car listed on several sites counts once at its lowest cash ask.
"""

from collections import Counter
from collections.abc import Callable
from decimal import ROUND_HALF_UP, Decimal
from statistics import median, quantiles

from hearth.offers.cars.analysis.evidence import claims, labels, model_year, number
from hearth.offers.cars.contracts import Row

_FEW = 5  # under this many cars the line gives the count and the cheapest only
_GROUPS = 5
_MAX_CHARS = 350

type Group = Callable[[Row], str | None]


def _ask(row: Row) -> Decimal | None:
    asks = [ask for claim in claims(row, "ask_usd") if (ask := number(claim, "USD")) is not None]
    return min(asks, default=None)


def _usd(value: Decimal | float) -> str:
    return f"${Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP):,}"


def trim_group(row: Row) -> str | None:
    found = {str(c.value) for c in claims(row, "trim") if isinstance(c.value, str)}
    names = {" ".join(name.casefold().split()) for name in found}
    return min(found) if len(names) == 1 else None


def year_group(row: Row) -> str | None:
    year = model_year(row)
    return str(year) if year is not None else None


def _groups(
    cars: list[tuple[Row, Decimal]], group: Group, label: str
) -> tuple[list[tuple[str, int]], int]:
    """Each group's part and car count in display order, and the count of cars without one."""
    asks: dict[str, list[Decimal]] = {}
    spelled: dict[str, Counter[str]] = {}
    for row, ask in cars:
        if (name := group(row)) is None:
            continue
        key = " ".join(name.casefold().split())
        asks.setdefault(key, []).append(ask)
        spelled.setdefault(key, Counter())[name] += 1
    if label == "year":
        order = sorted(asks)
    else:
        order = sorted(asks, key=lambda key: (-len(asks[key]), min(asks[key]), key))
    parts = [
        (
            f"{spelled[key].most_common(1)[0][0]} {len(asks[key])} from {_usd(min(asks[key]))}",
            len(asks[key]),
        )
        for key in order
    ]
    return parts, len(cars) - sum(len(found) for found in asks.values())


def _by(label: str, parts: list[tuple[str, int]], shown: int, unnamed: int) -> str:
    # The parts add up to the total: an agent read 57 of 75 cars as a discrepancy (2026-11-26).
    others = sum(count for _, count in parts[shown:])
    tail = (
        f"other {label}s {others}" if others else "",
        f"no {label} {unnamed}" if unnamed else "",
    )
    named = (text for text, _ in parts[:shown])
    return f" · by {label}: " + " · ".join(part for part in (*named, *tail) if part)


def ask_summary(
    rows: tuple[Row, ...], *, group: Group = trim_group, label: str = "trim"
) -> str | None:
    """Count, median, middle half and cheapest of in-bounds cars, then the commonest groups."""
    cars = [
        (row, ask)
        for row in rows
        if not claims(row, "unchecked_bound") and (ask := _ask(row)) is not None
    ]
    if not cars:
        return None
    asks = sorted(ask for _, ask in cars)
    unit = "car" if len(cars) == 1 else "cars"
    delivery = any(claims(row, "location_scope") and claims(row, "fulfillment") for row, _ in cars)
    scope = (
        "Listed asks including delivery offers, before shipping" if delivery else "Asks in bounds"
    )
    if not delivery and any("search from zip" in labels(row, "location_scope") for row, _ in cars):
        scope = "Listed asks from the ZIP search"
    line = f"{scope} · {len(cars):,} {unit}"
    if len(cars) < _FEW:
        return f"{line} · from {_usd(asks[0])}"
    low, _, high = quantiles([float(ask) for ask in asks], n=4, method="inclusive")
    line += (
        f" · median {_usd(median(asks))} · middle half {_usd(low)} to {_usd(high)}"
        f" · from {_usd(asks[0])}"
    )
    parts, unnamed = _groups(cars, group, label)
    shown = min(_GROUPS, len(parts))
    while shown and len(line + _by(label, parts, shown, unnamed)) > _MAX_CHARS:
        shown -= 1
    return line + _by(label, parts, shown, unnamed) if shown else line
