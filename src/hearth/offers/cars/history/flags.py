"""Screen VIN-bound evidence for situations worth checking with the seller."""

from decimal import Decimal
from itertools import combinations
from typing import Annotated

from pydantic import Field

from hearth.models import Frozen
from hearth.offers.cars.contracts import Ref
from hearth.offers.cars.history.observations import Observation
from hearth.offers.cars.history.timeline import TimelineNote, price_text

# Broad screening bounds, with three model years of exposure before judging mileage.
_MIN_MODEL_AGE = 3
_LOW_MI_PER_YEAR = 4_000
_HIGH_MI_PER_YEAR = 22_000
_DEALER_WINDOW_DAYS = 30
_LOW_ASK_RATIO = Decimal("0.75")


class ExpectedPrice(Frozen):
    usd: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
    refs: Annotated[tuple[Ref, ...], Field(min_length=1)]


def _usage(entries: tuple[Observation, ...], model_year: int | None) -> TimelineNote | None:
    for item in reversed(entries):
        year = model_year or item.model_year
        if item.day is None or year is None or item.miles is None or not item.exact_mileage:
            continue
        age = item.day.year - year
        if age < _MIN_MODEL_AGE:
            continue
        annual = round(item.miles / age)
        if annual < _LOW_MI_PER_YEAR or annual > _HIGH_MI_PER_YEAR:
            side = "Low" if annual < _LOW_MI_PER_YEAR else "High"
            return TimelineNote(
                text=f"{side} mileage for age · about {annual:,} mi/year over {age} model years",
                refs=(item.ref,),
                priority=94,
            )
        return None
    return None


def _cross_state(entries: tuple[Observation, ...]) -> TimelineNote | None:
    dealers = [
        item
        for item in entries
        if item.day is not None
        and item.seller_type == "dealer"
        and item.dealer_id
        and item.location
        and item.date_kind in {"listing date", "seen on listing"}
    ]
    for first, second in combinations(dealers, 2):
        assert first.day and second.day and first.location and second.location
        city1, _, state1 = first.location.rpartition(", ")
        city2, _, state2 = second.location.rpartition(", ")
        between = abs((second.day - first.day).days)
        if (
            first.dealer_id != second.dealer_id
            and state1 != state2
            and between <= _DEALER_WINDOW_DAYS
        ):
            when = "on the same day" if between == 0 else f"{between} days apart"
            return TimelineNote(
                text=f"Different dealers in {city1}, {state1} and {city2}, {state2} · {when}",
                refs=(first.ref, second.ref),
                priority=94,
            )
    return None


def market_price_flags(
    entries: tuple[Observation, ...], expected: ExpectedPrice
) -> tuple[TimelineNote, ...]:
    found = []
    for item in entries:
        if (
            item.price_kind != "ask"
            or item.price is None
            or not item.day
            or item.date_kind not in {"listing date", "seen on listing"}
            or item.price > expected.usd * _LOW_ASK_RATIO
        ):
            continue
        percent = round((expected.usd - item.price) * 100 / expected.usd)
        found.append(
            TimelineNote(
                text=(
                    f"Ask {price_text(item.price)} · {percent}% below market estimate "
                    f"of {price_text(expected.usd)}"
                ),
                refs=(item.ref, *expected.refs),
                priority=93,
            )
        )
    return tuple(found)


def evidence_flags(
    entries: tuple[Observation, ...],
    *,
    model_year: int | None = None,
    expected_price: ExpectedPrice | None = None,
) -> tuple[TimelineNote, ...]:
    description = tuple(
        TimelineNote(
            text=(
                ("Dealer" if item.seller_type == "dealer" else "Listing")
                + " description says "
                + ", ".join(item.description_flags)
            ),
            refs=(item.ref,),
            priority=95,
        )
        for item in entries
        if item.description_flags and item.seller_type != "private"
    )
    observed = tuple(note for note in (_usage(entries, model_year), _cross_state(entries)) if note)
    prices = market_price_flags(entries, expected_price) if expected_price else ()
    return (*description, *observed, *prices)
