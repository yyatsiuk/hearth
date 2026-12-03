from math import exp, log

import pytest

from hearth.offers.cars.analysis.market_model import (
    DepreciationProjection,
    MarketPoint,
    fit_market_model,
)
from hearth.offers.cars.analysis.variant_level import level_shift, shifted_model, with_level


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


def test_a_shifted_model_predicts_the_variant_level_with_the_base_slope() -> None:
    model = fit_market_model(_base())
    assert model is not None
    level = level_shift(model, _base()[:6], None)
    assert level is not None
    shifted = shifted_model(model, level)
    for year, miles in ((2016, 80_000), (2022, 20_000)):
        base = model.estimate(year, miles, None).expected
        assert shifted.estimate(year, miles, None).expected == pytest.approx(base * level.factor)
    assert shifted.residuals == model.residuals


def test_own_trims_compare_each_car_with_its_own_trim_prediction() -> None:
    trimmed = tuple(
        MarketPoint(p.year, p.miles, "Touring" if i % 3 else "EX", p.ask)
        for i, p in enumerate(_base())
    )
    model = fit_market_model(trimmed)
    assert model is not None
    level = level_shift(model, trimmed[:9], None, own_trims=True)
    assert level is not None
    expected = sorted(
        log(p.ask) - log(model.estimate(p.year, p.miles, p.trim).expected) for p in trimmed[:9]
    )[4]
    assert level.shift == pytest.approx(expected)
