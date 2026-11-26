"""The join of listings into homes, and each home against the asked bounds."""

from decimal import Decimal

import pytest
from tests.unit.homes.fixtures import listing, query

from hearth.homes.addresses import search_address
from hearth.homes.analysis import homes, join
from hearth.homes.normalize import feature_match, home_key, split_unit
from hearth.homes.places import parse_destination


@pytest.mark.parametrize(
    ("line", "street", "unit"),
    [
        ("909 E Oltorf St APT 201", "909 E Oltorf St", "201"),
        ("909 E  Oltorf St #201", "909 E Oltorf St", "201"),
        ("100 Example St Unit 1002", "100 Example St", "1002"),
        ("100 Example St   # 632", "100 Example St", "632"),
        ("100 Example St Unit A", "100 Example St", "A"),
        ("100 Example St", "100 Example St", None),
        # Two units sold together are not one unit of a street.
        ("2702 S 2nd St #1 & 2", "2702 S 2nd St #1 & 2", None),
    ],
)
def test_split_unit(line: str, street: str, unit: str | None) -> None:
    assert split_unit(line) == (street, unit)


def test_spellings_of_one_unit_key_the_same_home() -> None:
    assert home_key("909 East Oltorf Street", "#201", "78704") == home_key(
        "909 E Oltorf St", "201", "78704"
    )
    assert home_key("100 Example St", "A", "78704") == home_key("100 Example St", "a", "78704")
    # A building is not any one of its units, and the same street in another ZIP is not it.
    assert home_key("100 Example St", None, "00000") != home_key("100 Example St", "337", "00000")
    assert home_key("100 Example St", None, "00000") != home_key("100 Example St", None, "00000")


def test_join_keeps_units_and_buildings_apart() -> None:
    rows = (
        listing("zillow", "1", address="100 Example St", unit="503", zip="00000", rent_usd=6500),
        listing("trulia", "2", address="100 Example St", unit="#503", zip="00000", rent_usd=6500),
        listing("zillow", "3", address="100 Example St", zip="00000", rent_usd=5900),
        listing("zumper", "4", address="100 Example St", unit="504", zip="00000", rent_usd=6400),
    )
    groups = sorted(sorted(r.key for r in g) for g in join(rows))
    assert groups == [["trulia/2", "zillow/1"], ["zillow/3"], ["zumper/4"]]


@pytest.mark.parametrize(
    ("label", "matched"),
    [
        ("Laundry in unit", True),
        ("In-Unit Laundry", True),
        ("Washer & Dryer In Unit", True),
        ("On-site laundry", False),
        ("Laundry facility", False),
        ("Dryer", False),
    ],
)
def test_in_unit_laundry_needs_the_unit_word_on_one_label(label: str, matched: bool) -> None:
    assert feature_match("in-unit laundry", (label,)) is matched


def test_parking_matches_a_garage() -> None:
    assert feature_match("parking", ("Garage",))
    assert not feature_match("parking", ("Pets welcome",))


def test_bounds_give_in_out_and_could_not_be_checked() -> None:
    q = query(destination="00000", beds=(2, 2), price=(None, 6500), features=("in-unit laundry",))
    rows = (
        # States everything and fits.
        listing(
            "zumper",
            "a",
            address="1 A St",
            zip="00000",
            rent_usd=6000,
            price_basis="unit",
            beds=2,
            feature="In-Unit Laundry",
        ),
        # Over the ceiling.
        listing(
            "zillow", "b", address="2 B St", zip="00000", rent_usd=7000, price_basis="unit", beds=2
        ),
        # Fits, but shows no laundry: unknown is not a match, and not a miss either.
        listing(
            "trulia", "c", address="3 C St", zip="00000", rent_usd=5000, price_basis="unit", beds=2
        ),
        # A building's price over every unit size cannot price the 2-bedroom.
        listing(
            "hotpads",
            "d",
            address="4 D St",
            zip="00000",
            rent_usd=3700,
            price_basis="from",
            beds=0,
            beds_high=2,
            price_scope="all unit sizes",
            feature="In-unit laundry",
        ),
    )
    found = {h.offers[0].key: h for h in homes(q, rows)}
    assert found["zumper/a"].status == "in"
    assert found["zillow/b"].status == "out" and found["zillow/b"].misses == ("price",)
    assert found["trulia/c"].status == "unchecked" and found["trulia/c"].unknown == ("features",)
    assert found["hotpads/d"].status == "unchecked"
    assert set(found["hotpads/d"].unknown) == {"price", "beds"}


def test_neighbourhood_is_settled_only_by_the_sites_own_area() -> None:
    q = query(destination="Example District, San Francisco, CA")
    rows = (
        listing(
            "zumper",
            "a",
            address="1 A St",
            city="San Francisco",
            state="CA",
            rent_usd=1,
            in_area=True,
        ),
        listing(
            "zumper",
            "b",
            address="2 B St",
            city="San Francisco",
            state="CA",
            rent_usd=1,
            in_area=False,
        ),
        listing("redfin", "c", address="3 C St", city="San Francisco", state="CA", rent_usd=1),
        listing(
            "zumper", "d", address="4 D St", city="Oakland", state="CA", rent_usd=1, in_area=True
        ),
    )
    found = {h.offers[0].key: h.status for h in homes(q, rows)}
    assert found == {
        "zumper/a": "in",
        "zumper/b": "out",
        "redfin/c": "unchecked",
        "zumper/d": "out",
    }


def test_radius_uses_the_listing_point() -> None:
    q = query(destination="98102", radius_mi=2)
    near = listing(
        "zillow",
        "a",
        address="1 A St",
        zip="98122",
        rent_usd=1,
        latitude=Decimal("47.6205"),
        longitude=Decimal("-122.3212"),
    )
    far = listing(
        "zillow",
        "b",
        address="2 B St",
        zip="98101",
        rent_usd=1,
        latitude=Decimal("47.0"),
        longitude=Decimal("-122.0"),
    )
    found = {h.offers[0].key: h.status for h in homes(q, (near, far))}
    assert found == {"zillow/a": "in", "zillow/b": "out"}


@pytest.mark.parametrize("text", ["Capitol Hill, Seattle", "9810", "Seattle, XX", ""])
def test_destination_shapes(text: str) -> None:
    with pytest.raises(ValueError, match="ZIP"):
        parse_destination(text)
    assert parse_destination("Example District, San Francisco, ca").hood == "Example District"


def test_redfin_prices_are_written_in_thousands() -> None:
    q = query("sale", "78704", beds=(3, None), price=(None, 900000), sort="price")
    assert search_address("redfin", q).url == (
        "https://www.redfin.com/zipcode/78704/filter/min-beds=3,max-price=900k,sort=lo-price"
    )
    rent = query("rent", "98102", beds=(1, 1), price=(2450, 6500))
    assert search_address("redfin", rent).url == (
        "https://www.redfin.com/zipcode/98102/apartments-for-rent/filter/"
        "min-beds=1,max-beds=1,min-price=2.45k,max-price=6.5k"
    )
