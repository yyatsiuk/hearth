"""Depreciation consumes the full checked inventory rather than its display slice."""

from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.cost.market import depreciation_cost, market_curve
from hearth.offers.cars.cost.models import Vehicle
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.registry import require_providers

_STAMP = datetime(2026, 11, 15, tzinfo=UTC)
_CAR = Vehicle(year=2024, make="Toyota", model="Camry")
_SHARED_VIN = "000TEST08KX000360"
_YEARS = (2024, 2019)


def _carmax() -> str:
    cards = []
    for year in _YEARS:
        for i in range(4):
            vin = f"\n  VIN: {_SHARED_VIN}" if year == 2024 and i == 0 else ""
            amount = 25_000 if year == 2024 else 18_000
            miles = 24_000 if year == 2024 else 76_000
            cards.append(
                f"- [{year} Toyota Camry LE](https://www.carmax.com/car/{year}{i})\n"
                f"  ${amount:,}*\n  {miles:,} mi{vin}"
            )
    return "\n\n".join(cards)


def _truecar_row(target: ReadTarget, year: int, i: int, miles: int, distance: int = 15) -> Row:
    root = Ref(
        source=target.source,
        url=target.url,
        read_at=_STAMP,
        locator=f"card {year}{i}",
    )
    observations = [
        Claim(field="year", value=year, unit=None, refs=(root,)),
        Claim(field="make", value="Toyota", unit=None, refs=(root,)),
        Claim(field="model", value="Camry", unit=None, refs=(root,)),
        Claim(field="condition", value="used", unit=None, refs=(root,)),
        Claim(field="sale_state", value="active", unit=None, refs=(root,)),
        Claim(field="miles", value=miles, unit="mi", refs=(root,)),
        Claim(field="origin_zip", value="98101", unit=None, refs=(root,)),
        Claim(field="distance_mi", value=distance, unit="mi", refs=(root,)),
        Claim(
            field="listing_url",
            value=f"https://www.truecar.com/used-cars-for-sale/listing/{year}{i}/",
            unit=None,
            refs=(root,),
        ),
        Claim(field="ask_usd", value=24_000 if year == 2024 else 17_000, unit="USD", refs=(root,)),
    ]
    if year == 2024 and i == 0:
        observations.append(Claim(field="vin", value=_SHARED_VIN, unit=None, refs=(root,)))
    return Row(key=f"truecar/{year}{i}", kind="listing", refs=(root,), claims=tuple(observations))


@pytest.mark.asyncio
@pytest.mark.parametrize("zip_code", [None, "98101"])
async def test_one_wide_search_across_platforms_checks_miles_and_counts_each_vin_once(
    zip_code: str | None,
) -> None:
    q = CarQuery(
        kind="value",
        topic="ownership_cost",
        make="Toyota",
        model="Camry",
        years=(2024, 2024),
        zip=zip_code,
        radius_mi=40 if zip_code else None,
        limit=1,
    )
    families = tuple(p for p in require_providers() if p.key in {"carmax", "truecar"})
    calls: list[ReadTarget] = []

    async def read(target: ReadTarget) -> Document:
        calls.append(target)
        doc = Document(url=target.url, final_url=target.url, fetched_at=_STAMP, status="ok")
        if target.source == "carmax":
            return doc.model_copy(update={"markdown": _carmax()})
        rows = tuple(
            _truecar_row(
                target,
                y,
                i,
                190_000 if i == 3 else 24_000 if y == 2024 else 76_000,
                distance=52 if i == 4 else 15,
            )
            for y in _YEARS
            for i in range(5)
        )
        return InventoryDocument(**doc.model_dump(), inventory=rows)

    market = await market_curve(q, _CAR, read, families=families, year=2026)
    assert {t.source for t in calls} == {"carmax", "truecar"} and len(calls) == 2
    target = next(t for t in calls if t.source == "truecar")
    filters = parse_qs(urlsplit(target.url).query)
    assert filters["yearLow"] == ["2014"] and filters["yearHigh"] == ["2024"]
    assert market.curve is not None
    if zip_code:
        assert "40 mi from ZIP 98101" in market.scope
        assert filters["searchRadius"] == ["40"]
        # The TrueCar card checks the physical scope of the same VIN listed at CarMax.
        assert market.platforms == ("carmax", "truecar")
        assert [p.count for p in market.curve.points] == [3, 3]
        assert all(p.median_ask is None for p in market.curve.points)
        assert depreciation_cost(market, _CAR, 5) is None
    else:
        assert "3,000" in market.scope
        assert filters["searchRadius"] == ["3000"]
        assert market.platforms == ("carmax", "truecar")
        assert [p.count for p in market.curve.points] == [7, 8]
        line = depreciation_cost(market, _CAR, 5)
        assert line is not None and line.period_usd == Decimal(7000)


@pytest.mark.asyncio
async def test_f150_uses_autotraders_public_model_slug() -> None:
    vehicle = Vehicle(year=2023, make="Ford", model="F-150")
    q = CarQuery(kind="value", topic="ownership_cost", make="Ford", model="F-150")
    (provider,) = (p for p in require_providers() if p.key == "autotrader")
    calls: list[str] = []

    async def read(target: ReadTarget) -> Document:
        calls.append(urlsplit(target.url).path)
        return Document(url=target.url, final_url=target.url, fetched_at=_STAMP, status="ok")

    await market_curve(q, vehicle, read, families=(provider,), year=2026)
    assert calls == ["/cars-for-sale/ford/f150/dallas-tx"]
