"""Price a variant (CR-V Hybrid) with the base model's age and mileage slope and its own level.

A variant sold for few years cannot give a five-year projection on its own: the CR-V Hybrid
has US model years from 2020, so a 2022 car has no five-year-older peers. The base model's
fit supplies the slope; the variant's own asks set the level.
"""

from dataclasses import dataclass, replace
from math import exp, log
from statistics import median

from .market_model import DepreciationProjection, MarketModel, MarketPoint

MIN_VARIANT_CARS = 5


@dataclass(frozen=True, slots=True)
class VariantLevel:
    """Median log ratio of the variant's asks to the base model's prediction."""

    shift: float
    cars: int

    @property
    def factor(self) -> float:
        return exp(self.shift)


def level_shift(
    model: MarketModel,
    variant: tuple[MarketPoint, ...],
    trim: str | None,
    *,
    own_trims: bool = False,
) -> VariantLevel | None:
    """Predict each variant car as it will be priced: with the subject's trim selector, or,
    for listings rated one by one, each car with its own trim."""
    if len(variant) < MIN_VARIANT_CARS:
        return None
    ratios = [
        log(p.ask) - log(model.estimate(p.year, p.miles, p.trim if own_trims else trim).expected)
        for p in variant
    ]
    return VariantLevel(median(ratios), len(variant))


def shifted_model(model: MarketModel, level: VariantLevel) -> MarketModel:
    """The base model's slopes and calibration at the variant's price level."""
    coefficients = replace(model.coefficients, intercept=model.coefficients.intercept + level.shift)
    return replace(model, coefficients=coefficients)


def with_level(projection: DepreciationProjection, level: VariantLevel) -> DepreciationProjection:
    return replace(
        projection,
        expected_now=projection.expected_now * level.factor,
        expected_future=projection.expected_future * level.factor,
    )
