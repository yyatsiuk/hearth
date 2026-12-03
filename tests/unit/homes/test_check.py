"""Where an asked rent stands among comparable units."""

from decimal import Decimal

from tests.unit.homes.fixtures import listing, query

from hearth.offers.homes.analysis import homes
from hearth.offers.homes.check import Subject, nearest, standing

ASKED = Subject(beds=2, price=Decimal(5200), baths=Decimal(2), sqft=1050)


def _unit(ident: str, rent: int, **fields: object) -> object:
    base = {
        "address": f"{ident} A St",
        "zip": "60614",
        "rent_usd": rent,
        "price_basis": "unit",
        "beds": 2,
        "baths": 2,
        "sqft": 1000,
    }
    stated = {k: v for k, v in {**base, **fields}.items() if v is not None}
    return listing("zillow", ident, **stated)  # type: ignore[arg-type]


def test_only_comparable_units_count() -> None:
    rows = (
        *(_unit(str(i), 5000 + 200 * i) for i in range(8)),
        _unit("bldg", 4000, price_basis="from"),  # a building's starting price
        _unit("baths", 4000, baths=4),  # baths more than one apart
        _unit("nobath", 4000, baths=None),  # baths not stated
        _unit("big", 4000, sqft=1400),  # more than 25% larger
        _unit("nosize", 6000, sqft=None),  # size not stated still compares
        _unit("three", 4000, beds=3),  # other bedrooms are outside the search
        _unit("away", 4000, zip="60622"),  # outside the place
    )
    found = standing(ASKED, homes(query(destination="60614", beds=(2, 2)), rows))
    assert len(found.comparables) == 9 and not found.rough
    assert found.left_out == {
        "building starting prices": 1,
        "baths more than one apart": 1,
        "without baths": 1,
        "size more than 25% apart": 1,
    }
    assert found.median == Decimal(5800) and found.cheapest == Decimal(5000)
    assert (found.low, found.high) == (Decimal(5400), Decimal(6000))
    assert found.position == "below the typical range"
    assert found.rate == Decimal("4.95") and found.rated == 8


def test_few_comparables_are_rough_and_the_position_is_still_given() -> None:
    rows = tuple(_unit(str(i), rent) for i, rent in enumerate((5000, 5200, 5400)))
    found = standing(ASKED, homes(query(destination="60614", beds=(2, 2)), rows))
    assert found.rough and found.position == "within the typical range"


def test_the_subject_is_not_its_own_comparable() -> None:
    rows = (_unit("me", 5200), _unit("other", 5600))
    found = standing(
        Subject(beds=2, price=Decimal(5200), key="zillow/me"),
        homes(query(destination="60614", beds=(2, 2)), rows),
    )
    assert [r.key for r in found.comparables] == ["zillow/other"]
    assert found.position == "below the typical range"


def test_nearest_prefers_size_then_price() -> None:
    rows = (
        _unit("far", 5200, sqft=1300),
        _unit("near", 7000, sqft=1040),
        _unit("mid", 5100, sqft=1100),
    )
    assert [r.key for r in nearest(ASKED, rows)] == ["zillow/near", "zillow/mid", "zillow/far"]
