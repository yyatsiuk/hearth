"""Check the asking-price model against known effects and held-out observations."""

from dataclasses import replace
from math import exp
from random import Random
from statistics import median

import pytest

from hearth.cars.analysis.market_model import (
    MarketPoint,
    Residuals,
    fit_market_model,
    project_depreciation,
)


def _points() -> tuple[MarketPoint, ...]:
    rng = Random(71)
    return tuple(
        MarketPoint(
            year,
            miles,
            trim,
            28000 * exp(-0.04 * miles / 10000 - 0.06 * (2026 - year) + effect + noise),
        )
        for i in range(72)
        for year, miles in [(2018 + i % 7, rng.randrange(10000, 120000))]
        for trim, effect in [("LE", 0.0) if i % 2 else (" XLE Premium ", 0.19)]
        for noise in [rng.gauss(0, 0.025)]
    )


def test_recovers_mileage_age_and_trim_with_outlier() -> None:
    points = _points()
    clean = fit_market_model(points)
    contaminated = fit_market_model((replace(points[0], ask=240000), *points[1:]))
    assert clean is not None and contaminated is not None
    assert contaminated.coefficients.mileage == pytest.approx(-0.04, abs=0.004)
    assert contaminated.coefficients.age == pytest.approx(-0.06, abs=0.006)
    low = contaminated.estimate(2022, 55000, " le ")
    high = contaminated.estimate(2022, 55000, "Xle AWD")
    assert high.expected / low.expected == pytest.approx(exp(0.19), abs=0.02)
    assert high.expected == pytest.approx(clean.estimate(2022, 55000, "XLE").expected, rel=0.01)
    assert contaminated.residuals.typical_error == median(
        abs(x) for x in contaminated.residuals.values
    )
    assert len(contaminated.residuals.values) == len(points)
    assert 0.01 < contaminated.residuals.typical_error < 0.035


def test_requires_size_span_and_identifiable_age_effect() -> None:
    points = _points()
    assert fit_market_model(points[:24]) is None
    assert fit_market_model(points[:25]) is not None
    assert (
        fit_market_model(tuple(replace(p, miles=30000 + i) for i, p in enumerate(points))) is None
    )
    assert fit_market_model(tuple(replace(p, year=2020) for p in points)) is None


def test_residual_quartile_edges_are_in_range() -> None:
    residuals = Residuals((-0.20, -0.10, 0.0, 0.10, 0.20))
    assert residuals.position(-0.101) == "below the typical range"
    assert residuals.position(-0.10) == "within the typical range"
    assert residuals.position(0.10) == "within the typical range"
    assert residuals.position(0.101) == "above the typical range"
    assert residuals.share_above(-0.10) == pytest.approx(0.6)


def test_extrapolation_and_rare_trim_are_disclosed() -> None:
    points = _points()
    model = fit_market_model(
        tuple(replace(p, trim="Touring") if i < 4 else p for i, p in enumerate(points))
    )
    assert model is not None
    rough = model.estimate(2017, 1, "Touring")
    assert rough.expected == model.estimate(2018, min(p.miles for p in points), None).expected
    assert rough.unapplied == (
        "mileage adjustment beyond the sample not applied",
        "model-year adjustment beyond the sample not applied",
        "trim adjustment not applied (fewer than five cars with that trim)",
    )
    assert model.estimate(2021, 50000, None).unapplied == (
        "trim adjustment not applied (trim unknown)",
    )


def test_depreciation_moves_both_variables_and_refuses_extrapolation() -> None:
    model = fit_market_model(_points())
    assert model is not None
    projection = project_depreciation(model, 2023, 40000, "XLE", years=2, miles_per_year=12000)
    assert projection is not None
    assert projection.expected_now == model.estimate(2023, 40000, "XLE").expected
    assert projection.expected_future == model.estimate(2021, 64000, "XLE").expected
    assert projection.sample_size == 72
    assert projection.typical_error == model.residuals.typical_error
    assert project_depreciation(model, 2019, 40000, "XLE", years=2, miles_per_year=12000) is None
    assert project_depreciation(model, 2023, 40000, "XLE", years=2, miles_per_year=50000) is None
