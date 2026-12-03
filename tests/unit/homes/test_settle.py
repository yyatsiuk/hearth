"""Settling an asked feature on a listing's own page."""

import json

from tests.unit.homes.fixtures import listing, next_data, page, query, snapshot

from hearth.offers.homes.analysis import homes
from hearth.offers.homes.detail import facts, settle
from hearth.offers.homes.settle import candidates, page_offer


def test_settle_has_it_does_not_or_not_stated() -> None:
    assert settle("in-unit laundry", ("In-home washers and dryers",)) == "has it"
    assert settle("in-unit laundry", ("On-site laundry", "Gym")) == "does not"
    assert settle("in-unit laundry", ("Gym", "Roof deck")) == "not stated"


def test_rent_listing_page_lines_stop_at_similar_homes() -> None:
    url = "https://www.rent.com/apartment/juniper-lc1"
    text = (
        "#### Laundry\n\n- In-home washers and dryers\n- Does this property have in-unit laundry?\n"
        "\n#### Similar apartments\n\n- Washer & Dryer In Unit\n"
    )
    plans = {
        "props": {
            "pageProps": {"pageData": {"listing": {"floorPlans": [{"amenities": ["Washer"]}]}}}
        }
    }
    found = facts("rentcom", page(url, text), snapshot(url, next_data(plans)))
    assert found.labels == ("Washer", "In-home washers and dryers")


def test_zumper_listing_page_gives_the_listing_facts() -> None:
    url = "https://www.zumper.com/address/207-kip-st"
    data = {
        "detail": {
            "entity": {
                "data": {
                    "address": "207 Kip St #510",
                    "price": 6295,
                    "bedrooms": 2,
                    "bathrooms": 1,
                    "square_feet": 1236,
                    "amenity_tags": ["In-Unit Laundry"],
                    "phone": "(312) 555-0100",
                    "description": "Call A Person",
                    "listed_on": 1795514617,
                }
            }
        }
    }
    ld = {
        "@type": "SingleFamilyResidence",
        "floorSize": "1236 sqft",
        "address": {
            "streetAddress": "207 Kip St #510",
            "addressLocality": "Chicago",
            "addressRegion": "IL",
            "postalCode": "60657",
        },
    }
    snap = snapshot(
        url,
        ({}, "window.__PRELOADED_STATE__ = " + json.dumps(data) + ";"),
        ({"type": "application/ld+json"}, json.dumps(ld)),
    )
    found = facts("zumper", page(url, "Listing"), snap)
    assert (found.price, found.beds, found.sqft, found.zip) == (6295, (2, 2), (1236, 1236), "60657")
    assert found.labels == ("In-Unit Laundry",)


def test_a_page_that_says_no_makes_the_home_out_and_one_page_per_site() -> None:
    q = query(destination="98102", features=("in-unit laundry",))
    rows = tuple(
        listing(
            site,
            ident,
            address=f"{ident} E St",
            zip="98102",
            rent_usd=rent,
            listing_url=f"https://www.{host}/l/{ident}",
        )
        for site, host, ident, rent in (
            ("rentcom", "rent.com", "a", 1500),
            ("rentcom", "rent.com", "b", 1600),
            ("zumper", "zumper.com", "c", 1700),
        )
    )
    found = homes(q, rows)
    picks = candidates(q, found, refused=set(), room=5)
    assert [t.url for _, t in picks] == ["https://www.rent.com/l/a", "https://www.zumper.com/l/c"]
    base, where = picks[0]
    said, answers = page_offer(
        q, where, page(where.url, "- On-site laundry\n"), snapshot(where.url), base
    )
    assert answers == {"in-unit laundry": "does not"} and said is not None
    settled = {h.offers[0].key: h.status for h in homes(q, (*rows, said))}
    assert settled["rentcom/a"] == "out"
