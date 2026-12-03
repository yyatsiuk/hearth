"""A neighbourhood read through city and ZIP pages: rows count by their own area or ZIP."""

from tests.unit.homes.fixtures import STAMP, listing, query

from hearth.models import Document
from hearth.offers.homes.analysis import homes
from hearth.offers.homes.hood import main_zip, strip_area, with_zip
from hearth.offers.homes.service import landed


def test_a_city_page_is_accepted_for_a_neighbourhood_and_another_town_is_not() -> None:
    def doc(title: str) -> Document:
        url = "https://www.zillow.com/fernbrook-yards-chicago-il/rentals/"
        return Document(url=url, final_url=url, fetched_at=STAMP, status="ok", title=title)

    assert landed(doc("Rentals in Fernbrook Yards, Chicago"), "Fernbrook Yards", "Chicago") == (
        None,
        False,
    )
    assert landed(doc("Chicago IL Rentals"), "Fernbrook Yards", "Chicago") == (None, True)
    miss, _ = landed(doc("Rental Listings in Flagstaff AZ"), "Fernbrook Yards", "Chicago")
    assert miss is not None and "Flagstaff" in miss


def test_wider_pages_count_by_own_neighbourhood_or_the_main_zip() -> None:
    q = query(destination="Fernbrook Yards, Chicago, IL")
    named = tuple(
        listing(
            "zumper",
            str(i),
            address=f"{i} A St",
            zip=z,
            city="Chicago",
            state="IL",
            rent_usd=1,
            in_area=True,
        )
        for i, z in enumerate(("60614", "60614", "60657"))
    )
    assert main_zip(list(named)) == "60614"
    wide = strip_area(
        (
            listing(
                "zillow",
                "w",
                address="9 B St",
                zip="60614",
                city="Chicago",
                state="IL",
                rent_usd=1,
                in_area=True,
            ),
            listing(
                "zumper",
                "z",
                address="8 C St",
                zip="60614",
                city="Chicago",
                state="IL",
                rent_usd=1,
                in_area=False,
            ),
            listing(
                "redfin",
                "r",
                address="7 D St",
                zip="60657",
                city="Chicago",
                state="IL",
                rent_usd=1,
            ),
        )
    )
    found = {h.offers[0].key: h.status for h in homes(with_zip(q, "60614"), wide)}
    # Zillow's page flag is dropped (a city page), so its ZIP places it; Zumper's own
    # neighbourhood says no; Redfin's ZIP is not the main one, so it is not settled.
    assert found == {"zillow/w": "in", "zumper/z": "out", "redfin/r": "unchecked"}


def test_no_main_zip_when_none_holds_half() -> None:
    rows = [
        listing("zumper", str(i), address=f"{i} A St", zip=z, rent_usd=1, in_area=True)
        for i, z in enumerate(("60614", "60657", "60613"))
    ]
    assert main_zip(rows) is None
