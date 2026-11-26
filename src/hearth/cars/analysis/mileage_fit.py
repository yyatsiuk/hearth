"""A robust mileage adjustment based on exact, same-year odometer readings."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations
from statistics import median

from hearth.cars.contracts import Claim, Ref, Row

from .evidence import claims, mileage_interval, numeric, refs, sourced, uncertain_odometer
from .market import Comparable

_MIN_SPAN = 10_000
_UNIT = Decimal("1000")
_CENTS = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class MileageFit:
    median: Decimal | None
    claims: tuple[Claim, ...]


def _unavailable(reason: str, evidence: tuple[Ref, ...]) -> MileageFit:
    return MileageFit(None, (sourced("mileage_adjustment", reason, evidence),))


def exact_miles(row: Row) -> int | None:
    intervals = {mileage_interval(c) for c in claims(row, "miles")}
    interval = next(iter(intervals)) if len(intervals) == 1 else None
    if interval is None or interval[0] != interval[1] or uncertain_odometer(row):
        return None
    return int(interval[0]) if int(interval[0]) == interval[0] else None


def _money(value: Decimal) -> Decimal:
    return value.quantize(_CENTS, rounding=ROUND_HALF_UP)


def adjustment(subject: Comparable, group: tuple[Comparable, ...]) -> MileageFit:
    evidence = refs((subject.row, *(item.row for item in group)))
    miles = exact_miles(subject.row)
    year = numeric(subject.row, "year")
    fit = tuple(
        (mileage, item.amount)
        for item in group
        if numeric(item.row, "year") == year and (mileage := exact_miles(item.row)) is not None
    )
    known = sorted({mileage for mileage, _ in fit})
    message = "Needs five distinct exact mileages in the subject year spanning at least 10,000 mi"
    if len(known) < 5 or known[-1] - known[0] < _MIN_SPAN:
        return _unavailable(message, evidence)
    if miles is None or not known[0] <= miles <= known[-1]:
        return _unavailable("Subject mileage is outside the fitted span", evidence)
    slope = median((b - a) / (j - i) for (i, a), (j, b) in combinations(fit, 2) if j != i)
    if slope >= 0:
        return _unavailable("Same-year fit found no price decrease with mileage", evidence)
    normalized = tuple(
        item.amount + slope * (miles - peer)
        for item in group
        if (peer := exact_miles(item.row)) is not None
    )
    if len(normalized) != len(group) or min(normalized) <= 0:
        return _unavailable("Fit could not adjust every eligible ask", evidence)
    adjusted = median(normalized)
    delta = subject.amount - adjusted
    pct = (100 * delta / adjusted).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return MileageFit(
        adjusted,
        (
            sourced(
                "mileage_adjustment",
                f"Median of same-year pairwise slopes ({len(fit)} asks)",
                evidence,
            ),
            sourced("mileage_slope_per_1000_usd", _money(slope * _UNIT), evidence, "USD"),
            sourced("adjusted_median_usd", _money(adjusted), evidence, "USD"),
            sourced("adjusted_difference_usd", _money(delta), evidence, "USD"),
            sourced("adjusted_difference_pct", pct, evidence, "percent"),
        ),
    )
