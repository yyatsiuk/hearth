"""One ownership-cost entry point for an individual vehicle or a comparison."""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from hearth.cars.contracts import CarQuery, Coverage, Provider
from hearth.cars.cost.economy import (
    Selection,
    energy_cost,
    is_vehicle_url,
    resolve_cost_vehicle,
    subject,
)
from hearth.cars.cost.guides import guide_costs
from hearth.cars.cost.market import (
    Market,
    depreciation_row,
    inventory_url,
    market_curve,
)
from hearth.cars.cost.models import Assumptions, CostLine, CostReport, VehicleCost
from hearth.cars.cost.reader import ReadSet
from hearth.cars.registry import require_providers
from hearth.cars.service import CarArgumentError, Read

_DEFAULTS = Assumptions()
# Reads stop here, and the reply is built from what finished by _REPLY_S: both stay inside
# the client's 130 s deadline (daemon/batch_protocol.BATCH_REPLY_TIMEOUT_S).
_READS_S = 100
_REPLY_S = 115
_PACIFIC = ZoneInfo("America/Los_Angeles")
_MISSING = ("Energy", "Depreciation", "Insurance", "Maintenance and repairs", "Taxes and fees")


def _subjects(q: CarQuery | tuple[CarQuery, ...]) -> tuple[CarQuery, ...]:
    if isinstance(q, tuple):
        if not 2 <= len(q) <= 4:
            raise CarArgumentError("Ownership comparison needs two to four cars.")
        return q
    if not (q.make or q.model or q.years or q.trim or q.vin) and q.urls and len(q.urls) > 1:
        if len(q.urls) > 4 or not all(is_vehicle_url(url) for url in q.urls):
            raise CarArgumentError("Compare two to four numbered FuelEconomy.gov vehicle URLs.")
        return tuple(q.model_copy(update={"urls": (url,)}) for url in q.urls)
    return (q,)


def _validate(q: CarQuery, families: tuple[Provider, ...]) -> None:
    urls = q.urls or ()
    count = sum(is_vehicle_url(url) for url in urls)
    inventory = sum(inventory_url(url, families) for url in urls)
    if count > 1 or inventory > 1 or count + inventory != len(urls):
        raise CarArgumentError("Use one numbered EPA vehicle URL and at most one used search URL.")
    if q.years is not None and (q.years[0] is None or q.years[0] != q.years[1]):
        raise CarArgumentError("Ownership cost needs exactly one model year per car.")
    if not (q.vin or count or subject(q)):
        raise CarArgumentError(
            "Use a model year, make and model, VIN, or numbered EPA vehicle URL."
        )


async def _energy(
    q: CarQuery, read: Read, selected: Selection, assumptions: Assumptions
) -> tuple[CostLine | None, tuple[Coverage, ...]]:
    candidates = selected.alternatives
    if selected.rating:
        candidates = ((selected.configuration or "", selected.rating),)
    lines = []
    issues = []
    for description, rating in candidates:
        cost, issue = await energy_cost(q, read, rating, assumptions)
        if cost:
            lines.append(
                cost.model_copy(
                    update={"basis": f"{description} · {cost.basis}" if description else cost.basis}
                )
            )
        if issue and issue not in issues:
            issues.append(issue)
    if len(lines) <= 1:
        return next(iter(lines), None), tuple(issues)
    low, high = min(line.period_usd for line in lines), max(line.period_usd for line in lines)
    name = lines[0].name if len({line.name for line in lines}) == 1 else "Energy"
    return CostLine(
        name=name,
        period_usd=low,
        upper_period_usd=high if high != low else None,
        source=tuple(dict.fromkeys(ref for line in lines for ref in line.source)),
        basis=" ".join(dict.fromkeys(line.basis for line in lines)),
    ), tuple(issues)


def _now() -> float:
    return asyncio.get_running_loop().time()


def _finished[T](task: asyncio.Task[T], fallback: T, notes: list[str], name: str) -> T:
    """A finished part's result; an unfinished one is stopped and named in the notes."""
    if task.done():
        return task.result()
    task.cancel()
    # Let a stopped read unwind in the background; the reply does not wait for its teardown.
    task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
    notes.append(f"{name} did not finish before the call deadline.")
    return fallback


async def _case(
    q: CarQuery,
    read: Read,
    assumptions: Assumptions,
    families: tuple[Provider, ...],
    year: int,
    odometer_miles: int | None,
    reply_by: float,
) -> VehicleCost:
    selected = await resolve_cost_vehicle(q, read)
    coverage = list(selected.coverage)
    notes = [selected.note] if selected.note else []
    vehicle = selected.vehicle
    if vehicle is None:
        return VehicleCost(
            vehicle=vehicle, omitted=_MISSING, coverage=tuple(coverage), notes=tuple(notes)
        )

    guide = CarQuery(kind="value", topic="ownership_cost", make=vehicle.make, model=vehicle.model)
    market_task = asyncio.create_task(
        market_curve(q, vehicle, read, families=families, year=year, horizon=assumptions.years)
    )
    guide_task = asyncio.create_task(
        guide_costs(guide, read, families, assumptions, age=year - vehicle.year)
    )
    energy_task = asyncio.create_task(_energy(guide, read, selected, assumptions))
    parts = (market_task, guide_task, energy_task)
    await asyncio.wait(parts, timeout=max(0.0, reply_by - _now()))
    market = _finished(market_task, Market(), notes, "Listings")
    benchmarks, guide_coverage = _finished(
        guide_task, ((), ()), notes, "Insurance and repair guides"
    )
    energy, energy_coverage = _finished(energy_task, (None, ()), notes, "Energy prices")
    coverage.extend((*market.coverage, *guide_coverage))
    lines = []
    if energy:
        lines.append(energy)
    coverage.extend(energy_coverage)
    depreciation, gap = depreciation_row(
        market,
        vehicle,
        assumptions.years,
        odometer_miles=odometer_miles,
        trim=q.trim,
        miles_per_year=assumptions.miles_per_year,
    )
    if depreciation:
        lines.append(depreciation)
    lines.extend(benchmarks)
    names = {line.name for line in lines}
    included = names | ({"Energy"} if {"Fuel", "Electricity"} & names else set())
    omitted = [
        f"{name} ({gap})" if name == "Depreciation" and gap else name
        for name in _MISSING
        if name not in included
    ]
    if any(
        line.name == "Maintenance and repairs" and line.source[0].source == "repairpal"
        for line in lines
    ):
        omitted.append("scheduled maintenance")
    return VehicleCost(
        vehicle=vehicle,
        configuration=selected.configuration,
        configuration_source=selected.configuration_source,
        lines=tuple(lines),
        omitted=tuple(omitted),
        coverage=tuple(coverage),
        notes=tuple(notes),
        curve=market.curve,
        listings_sources=market.sources,
        listings_platforms=market.platforms,
        listings_scope=market.scope,
    )


async def ownership_cost(
    query: CarQuery | tuple[CarQuery, ...],
    read: Read,
    *,
    assumptions: Assumptions = _DEFAULTS,
    families: tuple[Provider, ...] | None = None,
    odometer_miles: int | None = None,
) -> CostReport:
    """Use shared assumptions. One query can compare two to four EPA URLs."""
    providers = require_providers() if families is None else families
    subjects = _subjects(query)
    for car in subjects:
        _validate(car, providers)
    start = _now()
    read_set = ReadSet(read, deadline=start + _READS_S)
    year = datetime.now(_PACIFIC).year
    cases = []
    for car in subjects:
        cases.append(
            await _case(
                car, read_set, assumptions, providers, year, odometer_miles, start + _REPLY_S
            )
        )
    return CostReport(assumptions=assumptions, cases=tuple(cases))
