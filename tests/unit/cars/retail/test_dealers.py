"""Reconstructed price panels and inventory cards. No network or captured pages."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import (
    Batch,
    CarQuery,
    Claim,
    Provider,
    ReadTarget,
    Ref,
    Report,
    Row,
)
from hearth.offers.cars.dealers import PROVIDERS
from hearth.offers.cars.render import render

LITHIA, AUTONATION = PROVIDERS
INDEX = "https://www.lithia.com/used-inventory/index.htm?make=Toyota&model=Camry"
DETAIL = "https://www.lithia.com/used/Toyota/2022-Toyota-Camry-0123456789abcdef0123456789abcdef.htm"
AUTO = "https://www.autonation.com/cars-for-sale/toyota-camry"
STAMP = datetime(2026, 11, 26, tzinfo=UTC)
MONTEREY = """# Used 2022 Toyota Camry XSE

VIN: 4T1K61AK8NUZZ0002
Stock #: TEST802
Odometer: 79,922 miles
Dealership: Example Motors Monterey

## Price details
Asking Price $24,991
Documentation Fee $85
Additional Dealer Fees $37
Emissions Charge $59
Selling Price $25,172

## Disclaimer
In Florida, documentation fee $999. Includes sales tax in Florida.

## Similar vehicles
2021 Toyota Camry SE
Selling price $11,200
1 owner
"""


def read(provider: Provider, url: str, body: str, **updates: object) -> Batch:
    q = CarQuery(kind="listings", urls=(url,), make="Toyota", model="Camry")
    (target,) = provider.targets(q)
    doc = Document(url=url, final_url=url, status="ok", markdown=body, fetched_at=STAMP)
    return provider.parse(q, target, doc.model_copy(update=updates))


def test_lithia_price_details_reconcile_with_distinct_bases_and_absent_tax() -> None:
    markdown = (
        "Used 2022 Toyota Camry XSE in the test showroom\n- Estimated price $1,500\n\n" + MONTEREY
    )
    batch = read(LITHIA, DETAIL, markdown, meta={"price": "25172"})
    (row,) = batch.rows
    fields = {c.field: c for c in row.claims}
    assert fields["vin"].value == "4T1K61AK8NUZZ0002"
    assert fields["miles"].value == 79922
    assert fields["stock_id"].value == "TEST802"
    money = {c.field: c.value for c in row.claims if c.unit == "USD"}
    assert money == {
        "ask_usd": 24991,
        "doc_fee_usd": 85,
        "additional_dealer_fees_usd": 37,
        "emissions_usd": 59,
        "selling_usd": 25172,
    }
    assert fields["fee_basis"].qualifier == "selling_usd"
    assert {"owners", "tax_basis", "days_listed", "distance_mi"}.isdisjoint(fields)
    assert fields["selling_usd"].refs[0].read_at == STAMP
    assert fields["selling_usd"].refs != fields["ask_usd"].refs
    assert batch.coverage[0].status == "ok"


def test_index_ignores_promotion_and_default_zip_while_preserving_source_total() -> None:
    body = f"""31 vehicles
- [Used 2022 Toyota Camry XSE]({DETAIL})
  Mileage: 79,922 miles
  $24,991 $25,172
## Finance specials
2025 Volvo XC60 Plus
$499 per month
"""
    batch = read(LITHIA, INDEX, body, final_url=INDEX + "&geoZip=60601&geoRadius=0")
    (row,) = batch.rows
    fields = {c.field: c.value for c in row.claims}
    assert fields["listing_url"] == DETAIL
    assert fields["miles"] == 79922
    assert {"ask_usd", "selling_usd", "origin_zip"}.isdisjoint(fields)
    assert batch.coverage[0].source_total == 31
    assert "60601" in batch.coverage[0].reason
    assert batch.followups == (ReadTarget(source="lithia", url=DETAIL, role="detail"),)


def test_autonation_cannot_turn_mixed_inventory_into_camrys() -> None:
    body = """15 results
## New 2025 Toyota Corolla Cross LE
Stock # T903
Selling Price: $27,000
## New 2025 Toyota bZ XLE
Stock # T904
Selling Price: $34,000"""
    batch = read(AUTONATION, AUTO, body)
    assert batch.rows == ()
    assert batch.coverage[0].source_total == 15 and batch.coverage[0].status == "partial"
    assert not AUTONATION.targets(CarQuery(kind="listings", make="Toyota", model="Camry"))


@pytest.mark.parametrize(
    "bad",
    [
        INDEX + "&make=Volvo",
        INDEX + "&email=private",
        DETAIL + "?checkout=yes",
        DETAIL.replace("www.lithia.com", "www.lithia.com.invalid"),
        AUTO + "/orders",
        AUTO.replace("https://", "https://user@"),
        AUTO + "#checkout",
    ],
)
def test_only_public_named_address_forms(bad: str) -> None:
    assert not any(p.matches(bad) for p in PROVIDERS)


def test_c18_compares_ledger_control_to_parsed_lithia_without_inventing_history() -> None:
    # Autotrader is in the marketplaces package; supply its dated control at the contract boundary.
    autotrader_url = "https://www.autotrader.com/cars-for-sale/vehicle/800000101"
    control = Ref(
        source="autotrader", url=autotrader_url, read_at=STAMP, locator="vehicle 800000101"
    )
    se = Row(
        key="autotrader/800000101",
        kind="listing",
        refs=(control,),
        claims=tuple(
            Claim(field=field, value=value, unit=unit, qualifier=qualifier, refs=(control,))
            for field, value, unit, qualifier in (
                ("year", 2019, None, None),
                ("make", "Toyota", None, None),
                ("model", "Camry", None, None),
                ("trim", "SE", None, None),
                ("vin", "4T1B11HK6KUZZ0001", None, None),
                ("location", "Lynnwood, WA", None, None),
                ("ask_usd", 22807, "USD", None),
                ("fee_basis", "$200 dealer fee included", None, None),
                ("tax_basis", "tax and license excluded", None, None),
                ("miles", 35112, "mi", "listing field"),
                ("miles", 27012, "mi", "dealer description"),
            )
        ),
    )
    parsed = read(LITHIA, DETAIL, MONTEREY)
    (xse,) = parsed.rows
    report = Report(
        rows=(se, xse),
        eligible=2,
        shown=2,
        excluded=(),
        coverage=parsed.coverage,
        sources=tuple(dict.fromkeys(r for row in (se, xse) for c in row.claims for r in c.refs)),
    )
    result = render(report, CarQuery(kind="compare", urls=(autotrader_url, DETAIL)))
    lines = {
        cells[1].strip(): cells[2:-1]
        for line in result.splitlines()
        if line.startswith("|")
        if (cells := line.split("|"))
    }
    assert "ZZ0001" in lines["VIN"][0]
    assert "ZZ0002" in lines["VIN"][1]
    assert all(token in lines["Price"][0] for token in ("$22,807", "$200"))
    assert all(token in lines["Mileage"][0] for token in ("35,112 mi", "27,012 mi"))
    assert all(token in lines["Price"][1] for token in ("$24,991", "$25,172"))
    assert "79,922 mi" in lines["Mileage"][1]
    assert lines["Title / accident"][1].strip() == "—"


def test_autonation_only_keeps_a_matching_card_with_its_own_stock_and_vin_link() -> None:
    body = """2 results
- [New 2022 Toyota Corolla LE](https://www.autonation.com/cars/4T1B11HK6KUZZ0001)
  Selling Price $15,200
- [Used 2022 Toyota Camry XSE](https://www.autonation.com/cars/4T1K61AK8NUZZ0002)
  Stock # TEST732
  Selling Price $25,172
  Vehicle location: Monterey, CA
"""
    (row,) = read(AUTONATION, AUTO, body).rows
    fields = {c.field: c.value for c in row.claims}
    assert fields["stock_id"] == "TEST732" and fields["vin"] == "4T1K61AK8NUZZ0002"
    assert fields["selling_usd"] == 25172 and "ask_usd" not in fields
    assert fields["location"] == "Monterey, CA" and fields["country"] == "US"


def test_lithia_only_reconciles_a_complete_matching_sum() -> None:
    batch = read(LITHIA, DETAIL, MONTEREY.replace("$25,172", "$25,272"))
    fields = {c.field: c.value for c in batch.rows[0].claims}
    assert fields["selling_usd"] == 25272 and "fee_basis" not in fields


def test_conflicting_vins_and_bare_stock_prefix_do_not_identify_an_offer() -> None:
    vehicle = "https://www.autonation.com/cars/4T1K61AK8NUZZ0002"
    bad = f"- [2022 Toyota Camry XSE]({vehicle})\nVIN: 4T1B11HK6KUZZ0001\nSelling price $25,172"
    assert not read(AUTONATION, AUTO, bad).rows
    assert not read(AUTONATION, AUTO, "## 2019 Toyota Camry\nStockholm\nSelling Price $20,300").rows
    assert not read(
        LITHIA, DETAIL, MONTEREY.replace("Stock #:", "VIN: 4T1B11HK6KUZZ0001\nStock #:")
    ).rows


def test_lithia_index_uses_the_labelled_second_amount_in_flat_card() -> None:
    body = f"""- [2020 Toyota Camry SE]({DETAIL.replace("2022-", "2020-")})
  ## $22,281$22,100 Price
  38,181 miles
"""
    result = read(LITHIA, INDEX, body)
    assert len(result.rows) == 1
    assert {c.value for c in result.rows[0].claims if c.field == "ask_usd"} == {22100}
    assert not any(c.field == "selling_usd" for c in result.rows[0].claims)


def test_ford_f150_heading_matches_a_hyphenated_model_and_bound_link() -> None:
    inventory = "https://www.lithia.com/used-inventory/index.htm?make=Ford&model=F-150"
    link = "https://www.lithia.com/used/Ford/2020-Ford-F150-12345678901234567890123456789012.htm"
    md = f"# Used Ford Trucks\n\n- [Used 2020 Ford F150 XLT]({link})\n  Price $29,200\n  68,000 mi"
    q = CarQuery(kind="listings", make="Ford", model="F-150", urls=(inventory,))
    (target,) = LITHIA.targets(q)
    doc = Document(url=inventory, final_url=inventory, status="ok", markdown=md, fetched_at=STAMP)
    (row,) = LITHIA.parse(q, target, doc).rows
    assert any(c.field == "model" and c.value == "F-150" for c in row.claims)
    assert any(c.field == "listing_url" and c.value == link for c in row.claims)


def test_lithia_zero_matching_banner_identifies_an_empty_search() -> None:
    batch = read(LITHIA, INDEX, "# Used Cars for Sale\n- **0 Vehicles Matching**")
    assert not batch.rows
    assert batch.coverage[0].source_total == 0
