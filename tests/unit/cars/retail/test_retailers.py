from datetime import UTC, datetime

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Provider
from hearth.offers.cars.retailers import PROVIDERS

CARMAX, CARVANA = PROVIDERS
MAX_INDEX = "https://www.carmax.com/cars/toyota/camry"
VANA_INDEX = "https://www.carvana.com/cars/toyota-camry"
VANA_VEHICLE = "https://www.carvana.com/vehicle/8000303"
STAMP = datetime(2026, 11, 26, tzinfo=UTC)


def page(p: Provider, url: str, body: str, *, links: tuple[str, ...] = ()) -> Batch:
    q = CarQuery(kind="listings", make="Toyota", model="Camry", urls=(url,))
    return p.parse(
        q,
        p.targets(q)[0],
        Document(url=url, final_url=url, markdown=body, links=links, status="ok", fetched_at=STAMP),
    )


def test_carvana_price_drop_needs_two_cash_operands_on_the_same_card() -> None:
    body = """26 results
## Used 2017 Toyota Camry
XLE • 104k miles
Original price $17,590
Current price $16,990
Est. payment $325/mo
$295 shipping
## Used 2018 Toyota Camry SE
34k miles
Price drop
Current price $18,900
"""
    batch = page(CARVANA, VANA_INDEX, body, links=(VANA_VEHICLE,))
    old, other = batch.rows
    fields = {c.field: c for c in old.claims}
    assert (fields["trim"].value, fields["miles"].value) == ("XLE", 104000)
    assert fields["miles"].qualifier == "104k miles"
    assert {k: c.value for k, c in fields.items() if c.unit == "USD"} == {
        "ask_usd": 16990,
        "prior_ask_usd": 17590,
        "drop_usd": 600,
        "shipping_usd": 295,
    }
    assert set(fields["drop_usd"].refs) == {*fields["prior_ask_usd"].refs, *fields["ask_usd"].refs}
    assert {"listing_url", "vin", "days_listed"}.isdisjoint(fields)
    assert batch.followups == ()
    assert not any(c.field == "drop_usd" for c in other.claims)
    assert batch.coverage[0].source_total == 26


def test_carvana_confirmed_detail_limits_history_to_this_vehicle() -> None:
    doc = """# 2021 Toyota Camry LE
17,507 miles
Single owner
No reported accidents
Vehicle price: $20,899
Shipping to: 98101
## Related vehicles
2021 Toyota Camry LE
$12,488
Clean title
"""
    (row,) = page(CARVANA, VANA_VEHICLE, doc).rows
    values = {c.field: c.value for c in row.claims}
    assert row.key == "carvana/8000303"
    assert values["miles"] == 17507 and values["owners"] == 1
    assert values["accident_label"] == "No reported accidents"
    assert values["ask_usd"] == 20899 and values["shipping_destination"] == "98101"
    assert {"location", "title_label", "days_listed"}.isdisjoint(values)


def test_carmax_store_pickup_and_shipping_are_separate_from_physical_locality() -> None:
    body = """17 cars
- [2020 Toyota Camry SE](https://www.carmax.com/car/11112222)
  $21,998*
  68K mi
  Available at CarMax Reno
  Pickup at CarMax Renton
  $399 shipping
  Delivery to Seattle, WA
  $379/mo
"""
    (row,) = page(CARMAX, MAX_INDEX, body).rows
    fields = {c.field: c for c in row.claims}
    assert fields["stock_id"].value == "11112222"
    assert fields["ask_usd"].value == 21998 and fields["shipping_usd"].value == 399
    assert fields["store"].value == "CarMax Reno"
    assert fields["pickup_store"].value == "CarMax Renton"
    assert fields["shipping_destination"].value == "Seattle, WA"
    assert fields["miles"].qualifier == "68K mi"
    assert {"origin_zip", "location", "distance_mi", "days_listed"}.isdisjoint(fields)
    (target,) = CARMAX.targets(
        CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101", radius_mi=25)
    )
    assert target.url == MAX_INDEX + "?location=seattle+wa"


def test_no_rows_or_followups_from_ok_verification_wall_or_blank_page() -> None:
    card = f"- [2019 Toyota Camry LE]({VANA_VEHICLE})\n  Vehicle price $12,987"
    for body, status in [(f"Verification failed\n{card}", "refused"), ("", "empty")]:
        batch = page(CARVANA, VANA_INDEX, body)
        assert (batch.rows, batch.followups, batch.coverage[0].status) == ((), (), status)
        assert batch.coverage[0].source_total is None


def test_unidentified_lookalike_cards_cannot_be_joined_by_miles_or_position() -> None:
    car = "## 2020 Toyota Camry SE\n31K miles\nCurrent price $20,000"
    batch = page(CARVANA, VANA_INDEX, car + "\n" + car, links=(VANA_VEHICLE,))
    assert not batch.rows and not batch.followups


def test_split_labels_keep_financing_and_trade_in_values_out_of_the_ask() -> None:
    for body in (
        "Estimated trade-in value\n$16,990",
        "Estimated monthly payment\n$325",
        "Lease payment\n$325",
        "MSRP\n$26,990",
        "Down payment\n$1,990",
    ):
        batch = page(CARVANA, VANA_VEHICLE, "# 2020 Toyota Camry LE\n" + body)
        assert not any(c.field == "ask_usd" for c in batch.rows[0].claims)


def test_split_spec_labels_on_detail_and_no_store_distance_as_odometer() -> None:
    body = """# 2020 Toyota Camry LE
VIN
4T1K61AK8NUZZ0002
Stock number
TEST853
Mileage
17,507
Distance to store • 12 mi
Pickup at CarMax Renton
10 miles from ZIP 98101
"""
    (row,) = page(CARVANA, VANA_VEHICLE, body).rows
    assert [c.value for c in row.claims if c.field == "miles"] == [17507]
    fields = {c.field: c.value for c in row.claims}
    assert fields["vin"] == "4T1K61AK8NUZZ0002" and fields["stock_id"] == "TEST853"
    assert {"origin_zip", "distance_mi"}.isdisjoint(fields)


def test_detail_url_and_stock_field_must_agree_at_carmax() -> None:
    batch = page(
        CARMAX,
        "https://www.carmax.com/car/11112222",
        "# 2020 Toyota Camry LE\nStock # 55556666\nVehicle price $17,303",
    )
    assert not batch.rows and not batch.followups


def test_changing_detail_id_and_subscription_walls_do_not_return_a_neighbor() -> None:
    q = CarQuery(kind="listings", urls=(VANA_VEHICLE,))
    (target,) = CARVANA.targets(q)
    doc = Document(
        url=VANA_VEHICLE,
        final_url="https://www.carvana.com/vehicle/12345",
        markdown="# 2020 Toyota Camry LE\n17,500 miles",
        status="ok",
        fetched_at=STAMP,
    )
    assert not CARVANA.parse(q, target, doc).rows
    wall = doc.model_copy(update={"final_url": VANA_VEHICLE, "http_status": 402})
    batch = CARVANA.parse(q, target, wall)
    assert not batch.rows and batch.coverage[0].status == "paywall"


def test_detail_page_title_supplies_primary_subject_before_other_named_cars() -> None:
    q = CarQuery(kind="value", topic="price", urls=(VANA_VEHICLE,))
    (target,) = CARVANA.targets(q)
    doc = Document(
        url=VANA_VEHICLE,
        final_url=VANA_VEHICLE,
        title="2020 Toyota Camry",
        markdown="VIN\n4T1K61AK8NUZZ0002\nPrice $18,000\n17,000 miles\n"
        "## Also viewed\n2022 Toyota Camry LE\nPrice $29,999",
        status="ok",
        fetched_at=STAMP,
    )
    (row,) = CARVANA.parse(q, target, doc).rows
    fields = {c.field: c.value for c in row.claims}
    assert (fields["year"], fields["ask_usd"], fields["miles"]) == (2020, 18000, 17000)
    assert "trim" not in fields


def test_compound_model_is_not_a_trim_of_another_requested_model() -> None:
    url = "https://www.carmax.com/cars/ford/bronco"
    q = CarQuery(kind="listings", make="Ford", model="Bronco", urls=(url,))
    (target,) = CARMAX.targets(q)
    doc = Document(
        url=url,
        final_url=url,
        status="ok",
        fetched_at=STAMP,
        markdown="- [2021 Ford Bronco Sport](/car/1234)\n  $18,998",
    )
    assert not CARMAX.parse(q, target, doc).rows


def test_price_pair_on_one_line_and_private_text_stays_off_the_row() -> None:
    body = """## 2017 Toyota Camry XLE
104k miles
Was $17,590, now $16,990
Seller: Private Person
Call 202-555-0100
Plate: EXAMPLE
"""
    batch = page(CARVANA, VANA_INDEX, body)
    (row,) = batch.rows
    assert {c.field: c.value for c in row.claims if c.unit == "USD"} == {
        "ask_usd": 16990,
        "prior_ask_usd": 17590,
        "drop_usd": 600,
    }
    assert all(
        token not in batch.model_dump_json() for token in ("Private Person", "555-0100", "EXAMPLE")
    )


def test_unpriced_or_linked_neighbor_can_still_make_a_card_locator_ambiguous() -> None:
    card = "## 2020 Toyota Camry SE\n31K miles\nCurrent price $20,000"
    unpriced = "## 2020 Toyota Camry SE\n31,000 miles\nContact for price"
    assert not page(CARVANA, VANA_INDEX, card + "\n" + unpriced).rows
    linked = f"- [2020 Toyota Camry SE]({VANA_VEHICLE})\n31K miles\nCurrent price $19,000"
    (only_known,) = page(CARVANA, VANA_INDEX, card + "\n" + linked).rows
    assert only_known.key == "carvana/8000303"


def test_carvana_price_drop_amount_is_not_the_asking_price() -> None:
    (row,) = page(
        CARVANA, VANA_VEHICLE, "# 2021 Toyota Camry LE\n17,507 miles\nPrice drop\n$1,000"
    ).rows
    assert not any(c.field in {"ask_usd", "drop_usd"} for c in row.claims)
