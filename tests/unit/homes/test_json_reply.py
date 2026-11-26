"""The compact JSON reply: each page listed once, every home, offer and claim kept."""

import json

from tests.unit.homes.fixtures import listing, query

from hearth.homes.analysis import homes
from hearth.homes.buildings import buildings
from hearth.homes.contracts import HomeReport
from hearth.homes.export import report_json


def test_json_lists_each_page_once_and_keeps_every_claim() -> None:
    q = query(destination="00000")
    rows = (
        listing(
            "zillow",
            "461",
            address="100 Example St",
            unit="461",
            zip="00000",
            rent_usd=6462,
            price_basis="unit",
            feature="Dishwasher",
        ),
        listing(
            "rentcom", "b", address="100 Example St", zip="00000", rent_usd=6462, price_basis="from"
        ),
        listing("trulia", "y", address="100 Example St", zip="00000", rent_usd=5759),
    )
    found = homes(q, rows)
    report = HomeReport(homes=found, coverage=(), listings=3, sources=())
    data = json.loads(report_json(q, report, buildings(found)))
    assert data["counts"]["homes"] == 3 and data["counts"]["offers"] == 3
    assert len(data["sources"]) == 3
    offers = [offer for home in data["homes"] for offer in home["offers"]]
    claims = sum(len(row.claims) for row in rows)
    kept = sum(len(o) - 3 - ("features" in o) + len(o.get("features", ())) for o in offers)
    assert kept == claims  # every claim is a plain field (src, id and locator added)
    unit = next(h for h in data["homes"] if h["offers"][0]["id"] == "zillow/461")
    assert unit["in_building"] == next(
        h["key"] for h in data["homes"] if h["offers"][0]["id"] == "rentcom/b"
    )
    assert unit["offers"][0]["features"] == ["Dishwasher"]
    assert unit["offers"][0]["rent_usd"] == 6462
