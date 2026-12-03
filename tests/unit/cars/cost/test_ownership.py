"""Exercise decisions over synthetic official records, inventory and public tables."""

import json
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from math import exp

import pytest

from hearth.models import Document
from hearth.offers.cars.analysis.market_model import MarketPoint, fit_market_model
from hearth.offers.cars.contracts import CarQuery, ReadTarget, Ref
from hearth.offers.cars.cost import Assumptions, ownership_cost, render_cost
from hearth.offers.cars.cost.curve import AgePoint, Curve, depreciation_curve
from hearth.offers.cars.cost.economy import resolve_vehicle
from hearth.offers.cars.cost.market import Market, depreciation_cost, market_curve
from hearth.offers.cars.cost.models import CostLine, CostReport, Vehicle, VehicleCost
from hearth.offers.cars.cost.prices import EIA, ELECTRIC_URL, GAS_URL
from hearth.offers.cars.official.economy import BASE
from hearth.offers.cars.registry import require_providers

STAMP = datetime(2026, 7, 17, 16, tzinfo=UTC)
_GAS_SERIES = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=EMM_EPMR_PTE_NUS_DPG&f=W"
GAS = f"""
Dollars per Gallon

| Series | 07/13/26 | 07/06/26 | Week change | View History |
|---|---|---|---|---|
| Regular | 4.125 | 4.170 | -.045 | [Series]({_GAS_SERIES}) |
"""
ELECTRIC = """
Cents per Kilowatthour

| State | Commercial | Residential | Residential |
|---|---|---|---|
| Region | May 2026 | May 2025 | May 2026 |
| California | 18.20 | 20.40 | 21.10 |
| U.S. Total | 12.90 | 15.10 | 17.25 |
"""
PETROL = BASE + "301"
BEV = BASE + "302"


@pytest.fixture(autouse=True)
def _no_real_publisher_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """ReadSet waits 3 s before a publisher's second read. These tests check the cost."""
    monkeypatch.setattr("hearth.offers.cars.cost.reader._SPACING_S", 0.0)


def _doc(t: ReadTarget, body: str) -> Document:
    return Document(
        url=t.url, final_url=t.url, status="ok", markdown=body, fetched_at=STAMP, http_status=200
    )


def _epa(identifier: str, model: str, fuel: str, metric: str) -> str:
    return (
        f"<vehicle><id>{identifier}</id><year>2024</year><make>Toyota</make>"
        f"<model>{model}</model><fuelType1>{fuel}</fuelType1>"
        f"{metric}<drive>Front-Wheel Drive</drive></vehicle>"
    )


@pytest.mark.asyncio
async def test_comparison_uses_shared_assumptions_and_energy_units() -> None:
    q = CarQuery(kind="value", topic="ownership_cost", urls=(PETROL, BEV))
    bodies = {
        PETROL: _epa("301", "Camry", "Regular Gasoline", "<comb08>25</comb08>"),
        BEV: _epa("302", "bZ4X FWD", "Electricity", "<comb08>110</comb08><combE>30.1255</combE>"),
        GAS_URL: GAS,
        ELECTRIC_URL: ELECTRIC,
    }

    async def read(target: ReadTarget) -> Document:
        if target.source == "repairpal":
            return _doc(target, "").model_copy(update={"status": "blocked", "http_status": 403})
        if target.source == "caredge_maintenance":
            return _doc(target, "").model_copy(update={"status": "not_found", "http_status": 404})
        return _doc(target, bodies[target.url])

    report = await ownership_cost(
        q, read, assumptions=Assumptions(years=3, miles_per_year=10_000), families=()
    )
    sedan, bev = report.cases
    assert sedan.total_usd == Decimal("4950")
    assert bev.total_usd == Decimal("1558.994625")
    assert "2026-07-13" in render_cost(report)
    assert "May 2026" in render_cost(report)
    assert "3 years, 10,000 mi/year" in render_cost(report)
    assert "Partial totals" in render_cost(report)
    assert "403" in sedan.coverage[0].reason
    assert all(item.status != "refused" for item in bev.coverage)


@pytest.mark.asyncio
async def test_ambiguous_options_never_fetch_the_first_config() -> None:
    q = CarQuery(
        kind="value", topic="ownership_cost", make="Toyota", model="Camry", years=(2024, 2024)
    )
    seen = []

    async def read(target: ReadTarget) -> Document:
        seen.append(target.url)
        return _doc(
            target,
            "<menuItems><menuItem><text>Auto, 4 cyl, 2.1 L</text><value>301</value></menuItem>"
            "<menuItem><text>Auto, 6 cyl, 3.2 L</text><value>302</value></menuItem></menuItems>",
        )

    selected = await resolve_vehicle(q, read)
    assert selected.rating is None
    assert len(seen) == 1 and "/menu/options?" in seen[0]
    assert selected.coverage[0].status == "partial"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (_epa("302", "Camry", "Regular Gasoline", "<comb08>25</comb08>"), "configuration"),
        (
            _epa(
                "301",
                "Camry",
                "Regular Gasoline",
                "<comb08>25</comb08><fuelType2>Electricity</fuelType2>",
            ),
            "charging",
        ),
    ],
)
async def test_wrong_id_and_plug_in_hybrid_withhold_energy(body: str, reason: str) -> None:
    q = CarQuery(kind="value", topic="ownership_cost", urls=(PETROL,))

    async def read(target: ReadTarget) -> Document:
        assert target.url == PETROL
        return _doc(target, body)

    selected = await resolve_vehicle(q, read)
    assert selected.rating is None
    assert reason in (selected.note or selected.coverage[0].reason)


@pytest.mark.asyncio
async def test_wide_carmax_search_feeds_both_endpoints_and_ignores_unpriced_cards() -> None:
    q = CarQuery(
        kind="value", topic="ownership_cost", make="Toyota", model="Camry", years=(2024, 2024)
    )
    cards = ["- [2019 Toyota Camry SE](https://www.carmax.com/car/9999)\n  25K mi"]
    for year, level in ((2024, 26000), (2019, 19000)):
        for index in range(5):
            cards.append(
                f"- [{year} Toyota Camry LE](https://www.carmax.com/car/{year}{index})\n"
                f"  LE·{30 + index}K mi\n  $149 shipping • Jul 20-22\n  ·\n"
                f"  ${level + index * 500:,}"
            )
    seen: Counter[str] = Counter()

    async def read(target: ReadTarget) -> Document:
        seen[target.url] += 1
        return _doc(target, "\n\n".join(cards))

    vehicle = Vehicle(year=2024, make="Toyota", model="Camry")
    market = await market_curve(
        q,
        vehicle,
        read,
        families=tuple(p for p in require_providers() if p.key == "carmax"),
        year=2026,
    )
    # One CarMax read with its published year filter spans both curve endpoints.
    assert seen == {"https://www.carmax.com/cars/toyota/camry?year=2014-2024": 1}
    assert market.curve and [(p.age, p.count) for p in market.curve.points] == [(2, 5), (7, 5)]
    dep = depreciation_cost(market, vehicle, 5)
    assert dep and dep.period_usd == 7000
    assert dep.source[0].read_at == STAMP


def test_eia_disagreed_series_is_withheld() -> None:
    q = CarQuery(kind="value", topic="ownership_cost", make="Toyota", model="Camry")
    target = ReadTarget(source="eia", url=GAS_URL, role="record")
    result = EIA.parse(q, target, _doc(target, GAS + "\n" + GAS.replace("4.125", "5.125")))
    assert result.coverage[0].status == "empty"
    assert not result.rows


@pytest.mark.asyncio
@pytest.mark.parametrize(("vin_drive", "found"), [("FWD/Front-Wheel Drive", True), ("AWD", False)])
async def test_vin_energy_requires_the_selected_drivetrain(vin_drive: str, found: bool) -> None:
    vin = "ZZZ000001TEST0001"
    q = CarQuery(kind="value", topic="ownership_cost", vin=vin)
    bodies = {
        "vpic": json.dumps(
            {
                "Count": 1,
                "Results": [
                    {
                        "VIN": vin,
                        "ErrorCode": "0",
                        "ModelYear": "2024",
                        "Make": "Toyota",
                        "Model": "Camry",
                        "DriveType": vin_drive,
                        "EngineCylinders": "4",
                        "DisplacementL": "2.1",
                        "FuelTypePrimary": "Gasoline",
                    }
                ],
            }
        )
    }

    async def read(target: ReadTarget) -> Document:
        if target.source == "vpic":
            return _doc(target, bodies["vpic"])
        if "/menu/options?" in target.url:
            return _doc(
                target,
                "<menuItems><menuItem><text>4 cyl, 2.1 L</text><value>301</value></menuItem>"
                "</menuItems>",
            )
        assert target.url == PETROL
        return _doc(
            target,
            _epa(
                "301",
                "Camry",
                "Regular Gasoline",
                "<comb08>25</comb08><displ>2.1</displ><cylinders>4</cylinders>",
            ),
        )

    selected = await resolve_vehicle(q, read)
    assert selected.vehicle == Vehicle(year=2024, make="Toyota", model="Camry")
    assert (selected.rating is not None) is found


async def test_ownership_hybrid_trims_show_both_configurations_at_one_read() -> None:
    q = CarQuery(
        kind="value",
        topic="ownership_cost",
        make="Honda",
        model="CR-V",
        trim="Hybrid",
        years=(2023, 2023),
    )
    known = {
        "year": "2023",
        "make": "Honda",
        "baseModel": "CR-V",
        "fuelType1": "Regular Gasoline",
        "displ": "2.0",
        "cylinders": "4",
    }
    config = [
        {**known, "model": "CR-V Hybrid FWD", "id": "301", "comb08": "40"},
        {**known, "model": "CR-V Hybrid AWD", "id": "302", "comb08": "37"},
        {**known, "model": "CR-V AWD", "id": "303", "comb08": "28"},
    ]
    seen = []

    async def read(t):
        seen.append(t)
        if t.url.endswith("vehicles.csv.zip"):
            return _doc(t, json.dumps(config))
        if t.url == GAS_URL:
            return _doc(t, GAS)
        return _doc(t, "").model_copy(update={"status": "not_found", "http_status": 404})

    report = await ownership_cost(q, read, families=())
    answer = render_cost(report)
    assert "Hybrid FWD" in answer and "Hybrid AWD" in answer
    assert "28 mpg" not in answer
    assert sum(t.source == "epa" for t in seen) == 1


def test_ownership_uses_age_for_starting_mileage() -> None:
    points = tuple(
        MarketPoint(
            2014 + i % 10,
            21_000 + i * 2500,
            "SE",
            32000 * exp(-0.01 * i - 0.045 * (2023 - (2014 + i % 10))),
        )
        for i in range(35)
    )
    fitted = fit_market_model(points)
    assert fitted is not None
    receipt = Ref(
        source="autotempest",
        url="https://www.autotempest.com/results",
        read_at=STAMP,
        locator="Synthetic inventory",
    )
    market = Market(
        curve=depreciation_curve((), as_of_year=2026),
        fit=fitted,
        fit_sources=(receipt,),
        points=points,
    )
    derived = depreciation_cost(market, Vehicle(year=2023, make="Honda", model="CR-V"), 5)
    assert derived and "36,000 mi (assumed 12,000 mi/year of age)" in derived.basis
    # 2026-11-26: a buyer could not tell whether a CR-V Hybrid's figure came from hybrids only.
    assert derived.basis.startswith("Sample: CR-V cars of all trims, model years 2014 to 2023.")


def test_age_medians_are_labelled_by_their_role_in_the_depreciation_row() -> None:
    receipt = Ref(source="truecar", url="https://www.truecar.com/x", read_at=STAMP, locator="x")
    points = (
        AgePoint(age=3, count=6, median_ask=Decimal(26000), drop_usd=None, drop_pct=None),
        AgePoint(age=8, count=5, median_ask=Decimal(15000), drop_usd=None, drop_pct=None),
    )

    def reply(basis: str) -> str:
        line = CostLine(
            name="Depreciation", period_usd=Decimal(9000), source=(receipt,), basis=basis
        )
        case = VehicleCost(
            vehicle=Vehicle(year=2023, make="Honda", model="CR-V"),
            lines=(line,),
            omitted=(),
            curve=Curve(as_of_year=2026, points=points, sweet_spot_age=None),
            listings_sources=(receipt,),
            listings_platforms=("truecar",),
        )
        return render_cost(CostReport(assumptions=Assumptions(), cases=(case,)))

    fitted = reply("Fitted asking-price model · 197 cars · 5.4% typical error.")
    assert "Asking-price medians by age (min n=5), for reference, not the basis" in fitted
    cohort = reply("Cohort medians · Age 3 minus age 8 median asks (n=6, 5).")
    assert "Asking-price medians by age (min n=5), the basis of the depreciation row" in cohort
