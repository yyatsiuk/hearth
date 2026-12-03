"""Expected asks by model year from one fitted model: value lost per year of age.

A buyer asking how much a model loses per year between two and six years old has no single
year and no odometer. One fit over the range prices each model year at 12,000 miles per year
of age (the ownership-cost assumption), so each step down the table is one more year and
12,000 more miles.
"""

from collections import Counter
from dataclasses import dataclass

from .market_model import MarketModel

MILES_PER_YEAR = 12_000
# Fewest cars of a model year behind its row; the trim and variant levels use the same five.
MIN_YEAR_CARS = 5
OUTSIDE = "outside the observed years or mileage"


@dataclass(frozen=True, slots=True)
class YearRow:
    year: int
    miles: int
    cars: int
    expected: float | None
    note: str = ""
    drop_usd: float | None = None
    drop_pct: float | None = None


@dataclass(frozen=True, slots=True)
class YearTable:
    rows: tuple[YearRow, ...]  # newest model year first
    unapplied: tuple[str, ...]
    average_usd: float | None
    average_pct: float | None
    steps: int


def assumed_miles(year: int, as_of_year: int, supplied: int | None) -> int:
    return supplied if supplied is not None else max(0, as_of_year - year) * MILES_PER_YEAR


def _inside(model: MarketModel, year: int, miles: int) -> bool:
    low_year, high_year = model.year_bounds
    low_miles, high_miles = model.mileage_bounds
    return low_year <= year <= high_year and low_miles <= miles <= high_miles


def _row(
    model: MarketModel, year: int, miles: int, cars: int, trim: str | None, factor: float
) -> tuple[YearRow, tuple[str, ...]]:
    if not _inside(model, year, miles):
        return YearRow(year, miles, cars, None, OUTSIDE), ()
    if cars < MIN_YEAR_CARS:
        return YearRow(year, miles, cars, None, f"too few cars ({cars} of {MIN_YEAR_CARS})"), ()
    estimate = model.estimate(year, miles, trim)
    return YearRow(year, miles, cars, estimate.expected * factor), estimate.unapplied


def _with_drop(row: YearRow, older: YearRow | None) -> YearRow:
    if row.expected is None or older is None or older.expected is None:
        return row
    drop = row.expected - older.expected
    return YearRow(row.year, row.miles, row.cars, row.expected, row.note, drop, drop / row.expected)


def year_table(
    model: MarketModel,
    years: tuple[int, int],
    as_of_year: int,
    *,
    miles: int | None,
    trim: str | None,
    cars: Counter[int],
    factor: float = 1.0,
) -> YearTable:
    """One row per model year, newest first; `factor` is a variant's price level."""
    low, high = years
    found = [
        _row(model, year, assumed_miles(year, as_of_year, miles), cars[year], trim, factor)
        for year in range(high, low - 1, -1)
    ]
    plain = [row for row, _ in found]
    rows = tuple(
        _with_drop(row, plain[index + 1] if index + 1 < len(plain) else None)
        for index, row in enumerate(plain)
    )
    drops = [(row.drop_usd, row.drop_pct) for row in rows if row.drop_usd is not None]
    steps = len(drops)
    return YearTable(
        rows,
        tuple(dict.fromkeys(note for _, notes in found for note in notes)),
        sum(usd for usd, _ in drops) / steps if steps else None,
        sum(pct or 0.0 for _, pct in drops) / steps if steps else None,
        steps,
    )
