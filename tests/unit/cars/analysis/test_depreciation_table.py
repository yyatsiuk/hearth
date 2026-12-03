"""One fit gives the expected ask for each model year and the drop to the next older year."""

from collections import Counter
from math import exp

import pytest

from hearth.offers.cars.analysis.depreciation_table import assumed_miles, year_table
from hearth.offers.cars.analysis.market_model import MarketModel, MarketPoint, fit_market_model

AGE, MILE = 0.06, 0.04  # log-ask lost per year of age and per 10,000 miles


def _model() -> MarketModel:
    points = tuple(
        MarketPoint(year, miles, None, 30000 * exp(-MILE * miles / 10000 - AGE * (2026 - year)))
        for i in range(70)
        for year, miles in [(2018 + i % 7, 8000 + (i * 7919) % 110000)]
    )
    model = fit_market_model(points)
    assert model is not None
    return model


def test_assumed_mileage_is_twelve_thousand_per_year_of_age() -> None:
    assert assumed_miles(2022, 2026, None) == 48000
    assert assumed_miles(2026, 2026, None) == 0
    assert assumed_miles(2022, 2026, 31000) == 31000


def test_each_year_has_its_ask_and_the_drop_to_the_next_older_year() -> None:
    model = _model()
    cars = Counter({2023: 9, 2022: 11, 2021: 10, 2020: 8})
    table = year_table(model, (2020, 2023), 2026, miles=None, trim=None, cars=cars)
    assert [row.year for row in table.rows] == [2023, 2022, 2021, 2020]
    assert [row.miles for row in table.rows] == [36000, 48000, 60000, 72000]
    assert [row.cars for row in table.rows] == [9, 11, 10, 8]
    newest = table.rows[0]
    assert newest.expected == pytest.approx(model.estimate(2023, 36000, None).expected)
    # One year older at 12,000 more miles loses exp(-(age + 1.2 * mileage)) of the ask.
    step = 1 - exp(-(AGE + 1.2 * MILE))
    for row, older in zip(table.rows, table.rows[1:], strict=False):
        assert row.expected is not None and older.expected is not None
        assert row.drop_usd == pytest.approx(row.expected - older.expected)
        assert row.drop_pct == pytest.approx(step, abs=1e-6)
    assert table.rows[-1].drop_usd is None
    assert table.steps == 3
    assert table.average_pct == pytest.approx(step, abs=1e-6)
    drops = [row.drop_usd for row in table.rows[:-1]]
    assert table.average_usd == pytest.approx(sum(d for d in drops if d is not None) / 3)


def test_thin_and_unobserved_years_say_so_in_their_rows() -> None:
    model = _model()
    cars = Counter({2019: 9, 2018: 2})
    table = year_table(model, (2016, 2019), 2026, miles=50000, trim=None, cars=cars)
    by_year = {row.year: row for row in table.rows}
    assert by_year[2019].expected is not None and by_year[2019].miles == 50000
    assert by_year[2018].expected is None and by_year[2018].note == "too few cars (2 of 5)"
    assert by_year[2017].note == by_year[2016].note == "outside the observed years or mileage"
    # No priced older neighbour: no drop and no average.
    assert by_year[2019].drop_usd is None
    assert table.steps == 0 and table.average_usd is None and table.average_pct is None


def test_a_variant_level_scales_every_ask() -> None:
    model = _model()
    cars = Counter({2022: 9, 2021: 9})
    plain = year_table(model, (2021, 2022), 2026, miles=None, trim=None, cars=cars)
    shifted = year_table(model, (2021, 2022), 2026, miles=None, trim=None, cars=cars, factor=1.1)
    assert shifted.rows[0].expected == pytest.approx(1.1 * (plain.rows[0].expected or 0))
    assert shifted.average_pct == pytest.approx(plain.average_pct)
