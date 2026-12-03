"""A unit placed under its building, and a range address joined to a number inside it."""

from tests.unit.homes.fixtures import listing, query

from hearth.offers.homes.analysis import homes, join
from hearth.offers.homes.buildings import buildings


def _keys(groups: tuple) -> list[list[str]]:
    return sorted(sorted(row.key for row in group) for group in groups)


def test_a_range_address_joins_a_number_inside_it_when_the_building_name_matches() -> None:
    rows = (
        listing(
            "zillow",
            "1",
            address="2840-2852 Wexmoor Ave  E",
            zip="60614",
            building="Alder and Quince",
            rent_usd=1323,
            price_basis="from",
        ),
        listing(
            "redfin",
            "2",
            address="2852 Wexmoor Ave E",
            zip="60614",
            building="Alder & Quince",
            rent_usd=1323,
            price_basis="unit",
        ),
        # Inside the range, but another building: left apart.
        listing(
            "trulia",
            "3",
            address="2846 Wexmoor Ave E",
            zip="60614",
            building="Hollis",
            rent_usd=1500,
            price_basis="unit",
        ),
        # The same number range on another street: left apart.
        listing(
            "zumper",
            "4",
            address="2852 Brackett Ave E",
            zip="60614",
            building="Alder & Quince",
            rent_usd=1400,
            price_basis="unit",
        ),
    )
    assert _keys(join(rows)) == [["redfin/2", "zillow/1"], ["trulia/3"], ["zumper/4"]]


def test_a_range_never_joins_a_unit() -> None:
    rows = (
        listing(
            "zillow",
            "1",
            address="2840-2852 Wexmoor Ave E",
            zip="60614",
            building="Alder",
            rent_usd=1323,
        ),
        listing(
            "redfin",
            "2",
            address="2852 Wexmoor Ave E",
            unit="4",
            zip="60614",
            building="Alder",
            rent_usd=1400,
        ),
    )
    assert _keys(join(rows)) == [["redfin/2"], ["zillow/1"]]


def test_a_unit_is_placed_under_its_one_building_and_never_merged() -> None:
    q = query(destination="60614")
    rows = (
        listing(
            "zillow",
            "461",
            address="185 Tamsin St",
            unit="461",
            zip="60614",
            rent_usd=6462,
            price_basis="unit",
        ),
        listing(
            "rentcom",
            "b",
            address="185 Tamsin St",
            zip="60614",
            building="The Tamsin",
            rent_usd=6462,
            price_basis="from",
        ),
        # The same street number elsewhere, and a building with no unit of ours.
        listing("zumper", "x", address="185 Tamsin St", unit="2", zip="60657", rent_usd=5000),
        listing("trulia", "y", address="1200 Zed St", zip="60614", rent_usd=5759),
    )
    found = homes(q, rows)
    assert len(found) == 4  # the unit and its building stay two homes
    by_offer = {home.offers[0].key: home.key for home in found}
    assert buildings(found) == {by_offer["zillow/461"]: by_offer["rentcom/b"]}


def test_two_buildings_at_one_address_place_no_unit() -> None:
    q = query(destination="60614")
    rows = (
        listing("zillow", "u", address="185 Tamsin St", unit="461", zip="60614", rent_usd=1),
        listing("rentcom", "b", address="185 Tamsin St", zip="60614", rent_usd=1),
        # Not joined with the other building row (a different ZIP spelling is not shared).
        listing("hotpads", "c", address="185 Tamsin St", city="Chicago", rent_usd=1),
    )
    assert buildings(homes(q, rows)) == {}
