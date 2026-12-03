"""Offer coverage and vehicle-specific shipping from invented inventory cards."""

import json
from datetime import UTC, datetime

import pytest
from tests.unit.cars.test_listing_view import _listing, _render

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, report_json
from hearth.offers.cars.marketplaces.listings import listings
from hearth.offers.cars.marketplaces.structured import InventoryDocument, project
from hearth.offers.cars.registry import providers
from hearth.offers.cars.render import render
from hearth.offers.cars.service import research


async def test_unsupported_market_is_not_an_empty_search() -> None:
    query = CarQuery(kind="listings", market="new", make="Ford", model="Mustang", zip="75201")

    async def read(target: ReadTarget) -> Document:
        pytest.fail(f"unexpected read: {target.url}")

    report = await research(query, read, families=providers())
    answer = render(report, query)
    assert "No sources were asked" in answer
    assert "new-car inventory search" in answer
    assert "Excluded 0" not in answer


def test_partial_geography_reports_what_the_reader_saw() -> None:
    query = CarQuery(kind="listings", zip="98101", radius_mi=20)
    answer = _render(query, _listing("autotrader", "stock", ask_usd=23000))
    assert "verified" not in answer.splitlines()[0]
    assert "0 in bounds · 1 unchecked" in answer
    assert "20 mi from 98101" in answer
    assert "asking price" in answer


def _tile(stock: int, *fees: str) -> Node:
    return Node(
        "div",
        {"data-testid": "result-tile"},
        children=(
            Node("a", {"data-testid": "tile-link", "href": f"/vehicle/{stock}?refSource=srp"}),
            Node("span", {"data-testid": "down-payment"}, text="$800 cash down"),
            *(Node("span", {"data-testid": "shipping-cost"}, text=f) for f in fees),
        ),
    )


def test_shipping_quote_belongs_to_the_displayed_vehicle_link() -> None:
    url = "https://www.carvana.com/cars/toyota-camry"
    query = CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101", radius_mi=20)
    target = ReadTarget(source="carvana", role="inventory", url=url)
    cars = [
        {
            "@type": "Car",
            "name": "2021 Toyota Camry LE",
            "url": f"https://www.carvana.com/vehicle/{stock}",
            "offers": {"price": 20000, "priceCurrency": "USD"},
        }
        for stock in (101, 102, 103)
    ]
    snapshot = PageSnapshot(
        url,
        url,
        Node(
            "main",
            children=(
                Node("script", {"type": "application/ld+json"}, text=json.dumps(cars)),
                _tile(102, "$600 shipping", "$900 shipping"),
                _tile(104, "$1,850 shipping"),
                _tile(101, "$1,180 shipping"),
            ),
        ),
    )
    doc = Document(url=url, final_url=url, status="ok", fetched_at=datetime(2026, 1, 1, tzinfo=UTC))
    inventory = project(query, target, doc, snapshot)
    assert isinstance(inventory, InventoryDocument)
    assert {
        r.key: [c.value for c in r.claims if c.field == "shipping_usd"] for r in inventory.inventory
    } == {"carvana/101": [1180], "carvana/102": [], "carvana/103": []}
    report = listings(query, (Batch(rows=inventory.inventory, coverage=()),))
    result = render(report, query)
    assert "$1,180 delivery" in next(
        line for line in result.splitlines() if "/vehicle/101>" in line
    )
    assert "shipping fee unknown" in next(
        line for line in result.splitlines() if "/vehicle/103>" in line
    )
    assert "confirm shipping to this ZIP" in result


def test_delivery_and_physical_stock_have_distinct_location_counts() -> None:
    q = CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101", radius_mi=20)
    local = _listing("autotrader", "nearby", origin_zip="98101", distance_mi=8)
    remote = _listing(
        "carvana", "remote", origin_zip="98101", distance_mi=1800, shipping_destination="98101"
    )
    unknown = _listing("carvana", "unlocated")
    report = listings(q, (Batch(rows=(local, remote, unknown), coverage=()),))
    assert json.loads(report_json(report))["location_counts"] == {
        "in_bounds": 1,
        "delivery_to_zip": 1,
        "delivery_zip_unconfirmed": 1,
        "unchecked": 0,
    }
    text = render(report, q)
    assert "1 in bounds · 1 delivery to 98101 · 1 delivery ZIP unconfirmed" in text.splitlines()[0]
    assert "Asks in bounds · 3" not in text


def test_search_origin_is_not_the_cars_physical_zip() -> None:
    q = CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101")
    report = listings(
        q, (Batch(rows=(_listing("autotrader", "stock", origin_zip="98101"),), coverage=()),)
    )
    assert "1 searched from 98101 (stock ZIP unknown)" in render(report, q)
    assert json.loads(report_json(report))["location_counts"]["in_bounds"] == 0
