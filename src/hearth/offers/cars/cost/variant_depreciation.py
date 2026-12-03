"""Depreciation for a variant label: the base model's slope at the variant's price level."""

from dataclasses import dataclass

from hearth.offers.cars.analysis.asking_fit import money
from hearth.offers.cars.analysis.market_model import (
    DepreciationProjection,
    MarketModel,
    MarketPoint,
    project_depreciation,
)
from hearth.offers.cars.analysis.variant_level import (
    MIN_VARIANT_CARS,
    VariantLevel,
    level_shift,
    with_level,
)
from hearth.offers.cars.contracts import Ref
from hearth.offers.cars.cost.models import CostLine, Vehicle
from hearth.offers.cars.model_variants import variant_split


@dataclass(frozen=True, slots=True)
class VariantFit:
    """A variant label's market: the fit is on the base model, the level from the variant."""

    base: str
    label: str
    cars: int
    level: VariantLevel | None
    as_of_year: int


@dataclass(frozen=True, slots=True)
class Terms:
    years: int
    odometer_miles: int | None
    trim: str | None
    miles_per_year: int

    def current(self, vehicle: Vehicle, as_of_year: int) -> int:
        if self.odometer_miles is not None:
            return self.odometer_miles
        return max(0, as_of_year - vehicle.year) * self.miles_per_year

    @property
    def origin(self) -> str:
        if self.odometer_miles is not None:
            return "supplied odometer"
        return f"assumed {self.miles_per_year:,} mi/year of age"


def variant_fit(
    label: str,
    fit: MarketModel | None,
    points: tuple[MarketPoint, ...],
    trim: str | None,
    year: int,
) -> VariantFit | None:
    if (split := variant_split(label)) is None:
        return None
    level = level_shift(fit, points, trim) if fit else None
    return VariantFit(split[0], label, len(points), level, year)


def projection_line(
    sources: tuple[Ref, ...],
    estimate: DepreciationProjection,
    current: int,
    terms: Terms,
    note: str = "",
) -> CostLine:
    details = f" · {' · '.join(estimate.unapplied)}" if estimate.unapplied else ""
    return CostLine(
        name="Depreciation",
        period_usd=money(estimate.expected_now - estimate.expected_future),
        source=sources,
        basis=f"{note}Fitted asking-price model · {estimate.sample_size} cars · "
        f"{estimate.typical_error:.1%} typical error · {current:,} mi ({terms.origin}){details}.",
    )


def variant_line(
    fit: MarketModel | None,
    sources: tuple[Ref, ...],
    variant: VariantFit,
    vehicle: Vehicle,
    terms: Terms,
) -> CostLine | str:
    """The shifted projection, or the few words saying why there is none."""
    if fit is None or not sources:
        return f"no fitted {variant.base} model"
    if variant.level is None:
        return f"{variant.cars} {variant.label} cars, {MIN_VARIANT_CARS} needed for its price level"
    current = terms.current(vehicle, variant.as_of_year)
    estimate = project_depreciation(
        fit,
        vehicle.year,
        current,
        terms.trim,
        years=terms.years,
        miles_per_year=terms.miles_per_year,
    )
    if estimate is None:
        return f"outside the {variant.base} sample's years or mileage"
    level = variant.level
    note = (
        f"Age and mileage slope from {estimate.sample_size} {variant.base} cars; price level "
        f"from {level.cars} {variant.label} cars ({level.factor - 1:+.0%}). "
    )
    return projection_line(sources, with_level(estimate, level), current, terms, note)
