"""A shared listing link can have different evidence on its two source cards."""

import pytest
from tests.unit.cars.test_listing_view import _listing

from hearth.offers.cars.analysis.evidence import labels
from hearth.offers.cars.contracts import Batch, CarQuery, Coverage, Row
from hearth.offers.cars.marketplaces.coverage import InventoryCoverage
from hearth.offers.cars.marketplaces.listings import listings

_QUERY = CarQuery(kind="listings", zip="98101", radius_mi=50)
_SHARED = "https://www.autotrader.com/cars-for-sale/vehicle/899990"
_VIN = "000TEST023X000341"


def _batch(row: Row, *, requested: str | None = None) -> Batch:
    ref = row.refs[0]
    read = Coverage(
        source=ref.source,
        url=requested or ref.url,
        read_at=ref.read_at,
        status="partial",
        reason="",
    )
    return Batch(rows=(row,), coverage=(read,))


@pytest.mark.parametrize(
    ("aggregator_location", "reversed_batches"),
    [
        (None, False),
        (None, True),
        ("Miami, FL", False),
        ("Seattle, WA", False),
        ("Seattle, WA", True),
    ],
)
def test_duplicate_url_keeps_each_source_count_and_a_deterministic_checked_offer(
    reversed_batches: bool, aggregator_location: str | None
) -> None:
    agg = _batch(
        _listing(
            "autotempest",
            "agg",
            origin_platform="Autotrader",
            listing_url=_SHARED,
            **({"location": aggregator_location} if aggregator_location else {}),
        )
    )
    direct = _batch(_listing("autotrader", "direct", location="Seattle, WA", listing_url=_SHARED))
    other = _batch(_listing("lithia", "unknown", vin=_VIN))
    batches = (other, agg, direct)
    report = listings(_QUERY, batches[::-1] if reversed_batches else batches)
    (checked, unknown) = report.rows
    assert checked == next(r for r in listings(_QUERY, (direct,)).rows)
    assert set(labels(unknown, "unchecked_bound")) == {"50 mi from 98101"}
    counts = {
        c.source: (c.cards_read, c.in_bounds, c.unchecked)
        for c in report.coverage
        if isinstance(c, InventoryCoverage)
    }
    assert counts == {
        "lithia": (1, 0, 1),
        "autotrader": (1, 1, 0),
        "autotempest": (
            1,
            int(aggregator_location == "Seattle, WA"),
            int(aggregator_location is None),
        ),
    }


def test_condition_uses_the_matching_read_receipt_when_a_retail_search_redirects() -> None:
    requested = "https://www.lithia.com/used-inventory/index.htm?make=Toyota&model=Camry"
    landed = requested + "&geoZip=98101&geoRadius=50"
    original = _listing("lithia", "local", location="Seattle, WA")
    ref = original.refs[0].model_copy(update={"url": landed})
    row = original.model_copy(
        update={
            "refs": (ref,),
            "claims": tuple(
                c.model_copy(update={"refs": (ref,)})
                for c in original.claims
                if c.field != "condition"
            ),
        }
    )
    (checked,) = listings(_QUERY, (_batch(row, requested=requested),)).rows
    assert labels(checked, "condition") == {"used"}
    assert not labels(checked, "unchecked_bound")


def test_joined_delivery_does_not_certify_the_dealers_distance_or_source_receipt() -> None:
    dealer = _batch(_listing("lithia", "dealer", vin=_VIN))
    shipped = _batch(_listing("carvana", "retailer", vin=_VIN, location="Miami, FL"))
    result = listings(_QUERY, (dealer, shipped))
    (car,) = result.rows
    assert car.key == f"vin/{_VIN}"
    assert not any(c.field == "checked_distance_mi" for c in car.claims)
    fulfillment = tuple(c for c in car.claims if c.field == "fulfillment")
    assert len(fulfillment) == 1 and fulfillment[0].refs == shipped.rows[0].refs
    assert {
        c.source: (c.in_bounds, c.unchecked, c.delivery_zip_unconfirmed)
        for c in result.coverage
        if isinstance(c, InventoryCoverage)
    } == {"lithia": (0, 1, 0), "carvana": (0, 0, 1)}
