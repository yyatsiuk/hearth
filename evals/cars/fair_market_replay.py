#!/usr/bin/env python3
"""Deterministic offline replays through the fair-price service and compact reply."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

from methodology import MarketFixture, synthetic_vin
from transport import no_transport

from hearth.models import Document
from hearth.offers.cars.analysis.presentation import render_market
from hearth.offers.cars.contracts import CarQuery, ReadTarget, Report
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.service import research

AT = datetime(2026, 11, 25, 18, tzinfo=UTC)
SUBJECT = "https://www.autotrader.com/cars-for-sale/vehicle/100002"
INVENTORY = (
    "https://www.truecar.com/used-cars-for-sale/listings/toyota/camry/location-seattle-wa/"
    "?searchRadius=200&yearLow=2016&yearHigh=2022"
)


async def replay(count: int, *, wide: bool = False) -> tuple[CarQuery, Report]:
    q = CarQuery(kind="value", topic="fair", urls=(SUBJECT,), zip="98101", radius_mi=50)
    fixture = MarketFixture(SUBJECT, INVENTORY, AT)
    subject = fixture.row("100002", synthetic_vin(50), 22807, subject=True, extra={"miles": 40000})
    peers = tuple(
        fixture.row(
            f"peer-{i}", synthetic_vin(i), 23000 - i * 1000, extra={"miles": 25000 + i * 5000}
        )
        for i in range(count)
    )
    if wide:
        last = peers[-1]
        fields = tuple(
            claim.model_copy(update={"value": 75}) if claim.field == "distance_mi" else claim
            for claim in last.claims
            if claim.field not in {"title_label", "trim"}
        )
        peers = (*peers[:-1], last.model_copy(update={"claims": fields}))
    outsider = fixture.row(
        "out-of-years", synthetic_vin(99), 16000, extra={"year": 2015, "miles": 31000}
    )
    candidates = {
        SUBJECT: (subject,),
        INVENTORY: (*peers, outsider),
    }
    families = tuple(p for p in require_providers() if p.key in {"truecar", "autotrader"})

    async def read(target: ReadTarget) -> Document:
        return InventoryDocument(
            url=target.url,
            final_url=target.url,
            status="ok",
            fetched_at=AT,
            markdown="# Used Toyota Camry",
            inventory=candidates.get(target.url, ()),
        )

    return q, await research(q, read, families=families)


def score(q: CarQuery, report: Report, count: int) -> list[str]:
    summary = {c.field: c.value for c in report.rows[0].claims} if report.rows else {}
    expected: dict[str, str | int | Decimal] = {
        "unique_vehicles": count,
        "market_position": "above the typical range"
        if count == 5
        else "Not enough comparables (4)",
    }
    if count == 5:
        expected.update(
            sample_median_usd=21000,
            sample_q1_usd=20000,
            sample_q3_usd=22000,
            market_method="Median fallback using cars within one model year",
            difference_usd=1807,
            difference_pct=Decimal("8.6"),
            market_typical_error_pct=Decimal("7.3"),
            market_typical_low_usd=19535,
            market_typical_high_usd=22537,
        )
    failures = [
        f"{field}: got {summary.get(field)!r}, expected {value!r}"
        for field, value in expected.items()
        if summary.get(field) != value
    ]
    if count == 4 and "sample_median_usd" in summary:
        failures.append("An undersized sample produced a market median")
    if dict(report.excluded).get("model year outside ±1") != 1:
        failures.append("Expected one row outside the widest year band")
    output = render_market(report, q)
    if len(output) > 1500 or str(expected["market_position"]) not in output:
        failures.append("Compact reply did not contain the measured market result")
    return failures


async def main() -> int:
    failure_count = 0
    with no_transport() as attempts:
        for count in (5, 4):
            query, report = await replay(count)
            failures = score(query, report, count)
            failure_count += len(failures)
            status = "fail" if failures else "pass"
            print(f"fair-market/{count}-comparables | {status}")
            for failure in failures:
                print(f"  {failure}")
    return int(bool(failure_count or attempts))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
