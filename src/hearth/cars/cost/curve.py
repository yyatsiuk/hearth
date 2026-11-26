"""Model-year cohorts for a single model's contemporaneous listings."""

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal
from statistics import median
from typing import Annotated

from pydantic import Field, StrictInt

from hearth.models import Frozen

MIN_COHORT = 5


class Listing(Frozen):
    model_year: Annotated[StrictInt, Field(ge=1886)]
    mileage: Annotated[StrictInt, Field(ge=0)]
    asking_price: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]


class AgePoint(Frozen):
    age: int
    count: int
    median_ask: Decimal | None
    drop_usd: Decimal | None
    drop_pct: Decimal | None


class Curve(Frozen):
    as_of_year: int
    points: tuple[AgePoint, ...]
    sweet_spot_age: int | None


def _sweet_spot(points: dict[int, AgePoint]) -> int | None:
    # Two sustained, nonnegative losses at most half the previous loss resist one noisy year.
    for age, point in points.items():
        before, after = points.get(age - 1), points.get(age + 1)
        if before is None or after is None:
            continue
        previous, current, following = before.drop_usd, point.drop_usd, after.drop_usd
        if (
            previous is not None
            and previous > 0
            and current is not None
            and following is not None
            and 0 <= current <= previous / 2
            and 0 <= following <= previous / 2
        ):
            return age
    return None


def depreciation_curve(rows: Iterable[Listing], *, as_of_year: int) -> Curve:
    """Group by model age. Drops run from the given age to the next calendar age."""
    cohorts: dict[int, list[Decimal]] = defaultdict(list)
    for row in rows:
        if row.model_year <= as_of_year:
            cohorts[as_of_year - row.model_year].append(row.asking_price)
    medians = {age: median(asks) for age, asks in cohorts.items() if len(asks) >= MIN_COHORT}
    points: dict[int, AgePoint] = {}
    for age, asks in sorted(cohorts.items()):
        current, following = medians.get(age), medians.get(age + 1)
        drop = current - following if current is not None and following is not None else None
        points[age] = AgePoint(
            age=age,
            count=len(asks),
            median_ask=current,
            drop_usd=drop,
            drop_pct=drop / current * 100 if drop is not None and current is not None else None,
        )
    return Curve(
        as_of_year=as_of_year, points=tuple(points.values()), sweet_spot_age=_sweet_spot(points)
    )
