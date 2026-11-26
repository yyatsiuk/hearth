"""Depreciation asked without model years takes the six latest that are a year old."""

from hearth.daemon.offer_depreciation import default_years


def test_no_years_means_the_six_latest_model_years_at_least_one_year_old() -> None:
    assert default_years(2026) == (2020, 2025)
