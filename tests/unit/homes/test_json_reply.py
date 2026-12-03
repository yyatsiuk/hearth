"""The compact JSON reply: each page listed once, every home, offer and claim kept."""

import json

from tests.unit.homes.fixtures import listing, query

from hearth.offers.homes.analysis import homes
from hearth.offers.homes.contracts import HomeReport
from hearth.offers.homes.export import report_json


def test_json_lists_each_page_once_and_keeps_every_claim() -> None:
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
            feature="Dishwasher",
        ),
        listing(
            "rentcom", "b", address="185 Tamsin St", zip="60614", rent_usd=6462, price_basis="from"
        ),
        listing("trulia", "y", address="1200 Zed St", zip="60614", rent_usd=5759),
    )
    found = homes(q, rows)
    report = HomeReport(homes=found, coverage=(), listings=3, sources=())
    data = json.loads(report_json(q, report))
    assert data["counts"]["homes"] == 3 and data["counts"]["offers"] == 3
    assert len(data["sources"]) == 3
    place = ("address", "unit", "city", "state", "zip", "building")
    kept = 0
    for home in data["homes"]:
        shared = sum(name in home for name in place)  # said once, true of every offer
        for o in home["offers"]:
            listed = len(o) - 2 - ("locator" in o) - ("features" in o)  # less src and id
            kept += listed + len(o.get("features", ())) + shared
    assert kept == sum(len(row.claims) for row in rows)  # every claim is still there
    unit = next(h for h in data["homes"] if h["offers"][0]["id"] == "zillow/461")
    assert unit["in_building"] == next(
        h["key"] for h in data["homes"] if h["offers"][0]["id"] == "rentcom/b"
    )
    assert unit["offers"][0]["features"] == ["Dishwasher"]
    assert unit["offers"][0]["rent_usd"] == 6462


def test_json_follows_the_limit_and_the_asked_bounds() -> None:
    q = query(destination="60614", price=(None, 3000), limit=2)
    rows = tuple(
        listing("zillow", str(i), address=f"{i} A St", zip="60614", rent_usd=rent)
        for i, rent in enumerate((2000, 2500, 2800, 9000))
    )
    found = homes(q, rows)
    data = json.loads(report_json(q, HomeReport(homes=found, coverage=(), listings=4, sources=())))
    assert [h["offers"][0]["rent_usd"] for h in data["homes"]] == [2000, 2500]
    assert data["counts"] == {
        "listings": 4,
        "homes": 4,
        "in_bounds": 3,
        "not_checked": 0,
        "outside": 1,
        "offers": 4,
        "shown": 2,
    }
