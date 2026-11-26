from math import exp, log

import pytest

from hearth.cars.analysis.market_model import (
    DepreciationProjection,
    MarketPoint,
    fit_market_model,
)
from hearth.cars.analysis.variant_level import level_shift, with_level


def _ask(year: int, miles: int) -> float:
    return 30_000 * exp(-0.09 * (2024 - year) - 0.04 * miles / 10_000)


def _base() -> tuple[MarketPoint, ...]:
    # Small alternating noise keeps the leave-one-out calibration finite.
    return tuple(
        MarketPoint(year, miles, None, _ask(year, miles) * (1.02 if index % 2 else 0.98))
        for index, (year, miles) in enumerate(
            (2014 + i % 10, 15_000 + 4_000 * i) for i in range(40)
        )
    )


def test_the_level_is_the_median_log_ratio_of_variant_asks_to_the_base_fit() -> None:
    model = fit_market_model(_base())
    assert model is not None
    variant = tuple(
        MarketPoint(year, miles, None, _ask(year, miles) * premium)
        for (year, miles), premium in zip(
            ((2021, 30_000), (2022, 20_000), (2023, 15_000), (2021, 60_000), (2022, 45_000)),
            (1.05, 1.07, 1.07, 1.09, 1.20),
            strict=True,
        )
    )
    level = level_shift(model, variant, None)
    assert level is not None and level.cars == 5
    expected = log(1.07) + log(_ask(2022, 20_000) / model.estimate(2022, 20_000, None).expected)
    assert level.shift == pytest.approx(expected, abs=0.02)


def test_fewer_than_five_variant_cars_set_no_level() -> None:
    model = fit_market_model(_base())
    assert model is not None
    assert level_shift(model, _base()[:4], None) is None


def test_the_level_scales_both_ends_of_the_projection() -> None:
    model = fit_market_model(_base())
    assert model is not None
    level = level_shift(model, _base()[:6], None)
    assert level is not None
    base = DepreciationProjection(20_000.0, 12_000.0, 40, 0.05, ())
    lifted = with_level(base, level)
    assert lifted.expected_now == pytest.approx(20_000 * exp(level.shift))
    assert lifted.expected_future == pytest.approx(12_000 * exp(level.shift))
    assert (lifted.sample_size, lifted.typical_error) == (40, 0.05)
