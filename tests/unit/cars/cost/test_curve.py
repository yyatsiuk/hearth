from decimal import Decimal

from hearth.offers.cars.cost.curve import Listing, depreciation_curve


def _listings(age: int, ask: int, count: int = 5) -> tuple[Listing, ...]:
    return tuple(
        Listing(model_year=2026 - age, mileage=age * 10_000 + i, asking_price=Decimal(ask + i))
        for i in range(count)
    )


def test_adjacent_asking_price_drops_and_sustained_flattening() -> None:
    curve = depreciation_curve(
        (
            *_listings(0, 30_000),
            *_listings(1, 20_000),
            *_listings(2, 19_500),
            *_listings(3, 19_000),
        ),
        as_of_year=2026,
    )
    assert curve.points[0].median_ask == Decimal(30_002)
    assert curve.points[0].drop_usd == 10_000
    assert curve.points[0].drop_pct == Decimal(10_000) / Decimal(30_002) * 100
    assert curve.sweet_spot_age == 1


def test_sparse_or_missing_ages_never_create_an_annual_drop() -> None:
    curve = depreciation_curve(
        (
            *_listings(0, 30_000),
            *_listings(1, 25_000, 4),
            *_listings(3, 20_000),
            *_listings(4, 21_000),
        ),
        as_of_year=2026,
    )
    assert [point.age for point in curve.points] == [0, 1, 3, 4]
    assert curve.points[1].count == 4
    assert curve.points[1].median_ask is None
    assert [point.drop_usd for point in curve.points] == [None, None, -1000, None]
    assert curve.sweet_spot_age is None


def test_a_later_large_drop_withholds_the_sweet_spot() -> None:
    curve = depreciation_curve(
        (
            *_listings(0, 30_000),
            *_listings(1, 20_000),
            *_listings(2, 19_500),
            *_listings(3, 19_000),
            *_listings(4, 15_000),
        ),
        as_of_year=2026,
    )
    assert curve.sweet_spot_age is None
