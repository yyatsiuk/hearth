"""Vehicle detail sections bind their own price and odometer."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.source_reads import _result


@pytest.mark.parametrize(
    ("source", "url", "markdown", "ask", "miles"),
    [
        (
            "autotrader",
            "https://www.autotrader.com/cars-for-sale/vehicle/123456789",
            r"""
# Used 2020 Toyota Camry XSE FWD

Testville, WA (807 mi away)

21,595 mi

## Specs

2.5L 4-Cylinder Gas Engine

## Build Your Offer

Listing Price

$24,001

Doc Fee

\+ $200

Total Price

$24,201

Dealer Fees Included

See Your Estimated Monthly Payments

$350/mo.

Dealer Description

Stock #: ZZ1122 VIN: 000TEST02KX000371

Price Drop

$24,201

Great Price · $1,000 below market

123 Example Street Testville, WA 98999

## 2021 Toyota Avalon

- 391 mi
""",
            24201,
            21595,
        ),
        (
            "carvana",
            "https://www.carvana.com/vehicle/100001",
            """
# 2021 Toyota Camry

SE Sedan 4D30,123 miles

$22,990

was $23,490

## Why You'll Love This Camry

## Vehicle Details

Drivetrain

FWD

Fuel type

Gas

## 150-Point Inspection

History

Accident reported

[View Report](https://www.carfax.com/VehicleHistory/p/Report.cfx?partner=EXAMPLE&vin=000TEST02KX000371)

## More Cars You Might Like
""",
            22990,
            30123,
        ),
    ],
)
def test_detail_reads_hero_and_cash_quote(
    source: str, url: str, markdown: str, ask: int, miles: int
) -> None:
    q = CarQuery(kind="value", topic="fair", urls=(url,), zip="98101", radius_mi=50)
    provider = next(p for p in require_providers() if p.key == source)
    target = ReadTarget(source=source, url=url, role="subject")
    doc = Document(
        url=url, final_url=url, status="ok", fetched_at=datetime.now(UTC), markdown=markdown
    )
    (row,) = _result(q, provider, target, doc).rows
    assert [c.value for c in row.claims if c.field == "ask_usd"] == [ask]
    assert [c.value for c in row.claims if c.field == "miles"] == [miles]
    if source == "autotrader":
        assert [c.value for c in row.claims if c.field == "location_zip"] == ["98999"]
        assert [c.value for c in row.claims if c.field == "deal_label"] == ["Great Price"]
    if source == "carvana":
        assert [c.value for c in row.claims if c.field == "vin"] == ["000TEST02KX000371"]
        assert [c.value for c in row.claims if c.field == "drop_usd"] == [500]
        assert [c.value for c in row.claims if c.field == "accident_label"] == ["Accident reported"]
