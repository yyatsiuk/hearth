"""Delivery is a way to obtain a specific offer, independent of physical stock distance."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Row
from hearth.offers.cars.marketplaces.listings import listings
from hearth.offers.cars.registry import providers

_QUERY = CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101", radius_mi=50)
_STAMP = datetime(2026, 1, 1, tzinfo=UTC)
_VIN = "000TEST023X000341"
_URLS = {
    "carvana": "https://www.carvana.com/cars/toyota-camry",
    "carmax": "https://www.carmax.com/cars/toyota/camry",
    "autotempest": "https://www.autotempest.com/results?make=toyota&model=camry",
}


def _read(source: str, cards: str) -> Batch:
    url = _URLS[source]
    provider = next(p for p in providers() if p.key == source)
    target = ReadTarget(source=source, role="inventory", url=url)
    doc = Document(url=url, final_url=url, status="ok", markdown=cards, fetched_at=_STAMP)
    return provider.parse(_QUERY, target, doc)


def _card(source: str, stock: int, *lines: str) -> str:
    path = {"carvana": "vehicle", "carmax": "car"}[source]
    return "\n".join(
        (f"### [Used 2020 Toyota Camry SE](/{path}/{stock})", "Price: $21,000", *lines)
    )


def _values(row: Row, key: str) -> set[object]:
    return {c.value for c in row.claims if c.field == key}


def test_delivered_inventory_ignores_stock_radius_but_keeps_mileage_and_card_fees() -> None:
    inventory = _read(
        "carvana",
        "\n".join(
            (
                _card("carvana", 8100, "30,100 miles", "Location: Miami, FL", "$390 shipping"),
                _card("carvana", 8101, "30,200 miles"),
                _card("carvana", 8102, "130,500 miles", "Free shipping"),
                _card("carvana", 8103, "Delivery fee: $20"),
                _card("carvana", 8104, "34,000 miles", "Free shipping"),
            )
        ),
    )
    q = _QUERY.model_copy(update={"miles": (1000, 50000)})
    report = listings(q, (inventory,))
    by_id = {r.key.rsplit("/", 1)[1]: r for r in report.rows}
    assert set(by_id) == {"8100", "8101", "8103", "8104"}
    assert all(_values(r, "fulfillment") == {"delivered"} for r in report.rows)
    assert _values(by_id["8100"], "delivery_fee_usd") == {390}
    assert _values(by_id["8101"], "delivery_fee_usd") == set()
    assert _values(by_id["8104"], "delivery_fee_usd") == {0}
    assert _values(by_id["8103"], "unchecked_bound") == {"mileage"}
    assert report.rows[-1] == by_id["8103"]
    assert not _values(by_id["8100"], "checked_distance_mi")


@pytest.mark.parametrize(
    ("lines", "delivered", "fee"),
    [
        (("Pickup at CarMax Renton", "$599 shipping"), False, set()),
        (("Home delivery to 98101", "Transfer fee: $599"), True, set()),
        (("Home delivery to 98101", "Delivery fee: $150"), True, {150}),
        (("Home delivery to 60601", "Delivery fee: $150"), False, set()),
    ],
)
def test_carmax_store_transfer_is_separate_from_home_delivery(
    lines: tuple[str, ...], delivered: bool, fee: set[int]
) -> None:
    (row,) = listings(_QUERY, (_read("carmax", _card("carmax", 8199, *lines)),)).rows
    assert bool(_values(row, "fulfillment")) == delivered
    assert bool(_values(row, "unchecked_bound")) != delivered
    assert _values(row, "delivery_fee_usd") == fee


def test_shipping_is_bound_to_its_own_offer_before_vin_grouping() -> None:
    vana = _read("carvana", _card("carvana", 8421, f"VIN: {_VIN}", "Free shipping"))
    local = _read("carmax", _card("carmax", 8433, f"VIN: {_VIN}", "Location: Seattle, WA"))
    far = _read("carmax", _card("carmax", 8499, f"VIN: {_VIN}", "Location: Miami, FL"))
    (row,) = listings(_QUERY, (vana, local, far)).rows
    assert row.key == f"vin/{_VIN}"
    assert _values(row, "listing_url") == {
        "https://www.carvana.com/vehicle/8421",
        "https://www.carmax.com/car/8433",
    }
    assert _values(row, "checked_distance_mi")
    assert all(
        c.refs[0].source == "carvana"
        for c in row.claims
        if c.field in {"fulfillment", "delivery_fee_usd"}
    )


def test_aggregator_uses_the_identified_origin_platform_for_delivery() -> None:
    index = _read(
        "autotempest",
        """## Carvana Results
### [Used 2020 Toyota Camry](https://www.carvana.com/vehicle/8421)
$21,000
Delivery fee: $190
## Autotrader Results
### [Used 2020 Toyota Camry](https://www.autotrader.com/cars-for-sale/vehicle/8321)
$20,000""",
    )
    report = listings(_QUERY, (index,))
    assert len(report.rows) == 2
    shipped, physical = report.rows
    assert _values(shipped, "fulfillment") == {"delivered"}
    assert _values(shipped, "delivery_fee_usd") == {190}
    assert not _values(shipped, "unchecked_bound")
    assert _values(physical, "unchecked_bound") == {"50 mi from 98101"}


def test_pickup_only_and_destination_specific_fees_override_retailer_defaults() -> None:
    doc = _read(
        "carvana",
        "\n".join(
            (
                _card("carvana", 8190, "Pickup only", "Location: Miami, FL"),
                _card("carvana", 8191, "Shipping to 90001", "Shipping: $599"),
                _card("carvana", 8192, "Free shipping", "Shipping fee: $599"),
            )
        ),
    )
    searched = listings(_QUERY, (doc,))
    assert {r.key for r in searched.rows} == {"carvana/8191", "carvana/8192"}
    for row in searched.rows:
        assert _values(row, "fulfillment") == {"delivered"}
        assert _values(row, "shipping_usd")
        assert not _values(row, "delivery_fee_usd")
