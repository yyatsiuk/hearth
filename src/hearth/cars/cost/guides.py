"""Read two independent model benchmarks without submitting calculator inputs."""

import re
from decimal import Decimal

from hearth.cars.analysis.evidence import claims, number, numeric
from hearth.cars.contracts import CarQuery, Coverage, Provider, ReadTarget
from hearth.cars.cost.maintenance import MAINTENANCE, maintenance_url
from hearth.cars.cost.models import Assumptions, CostLine
from hearth.cars.cost.prices import REPAIRPAL, repairpal_url
from hearth.cars.cost.reader import failure, fetch
from hearth.cars.service import Read
from hearth.models import Document

type Outcome = CostLine | Coverage | None


def _insurance(
    q: CarQuery, target: ReadTarget, doc: Document, guide: Provider, assumptions: Assumptions
) -> CostLine | None:
    subject = re.escape(f"{q.make} {q.model}")
    insurance = re.search(
        rf"(?mi)^## {subject} Insurance\s*\n(.+?)(?=^#|\Z)",
        doc.markdown,
        re.S,
    )
    if not insurance:
        return None
    profile = insurance[1].casefold()
    age = re.search(r"national averages for a (\d{1,3})[- ]year[- ]old", profile)
    profile_terms = ("full coverage", "good driving record", "good credit", "single-car")
    if not age or not all(term in profile for term in profile_terms):
        return None
    rates = [c for row in guide.parse(q, target, doc).rows for c in claims(row, "insurance_usd")]
    if len(rates) != 1 or (total := number(rates[0], "USD")) is None or total <= 0:
        return None
    return CostLine(
        name="Insurance",
        period_usd=total / 5 * assumptions.years,
        source=rates[0].refs,
        basis=f"U.S. model estimate, age {age[1]}, full coverage, good record/credit, single car. "
        "Assumes a constant annual rate.",
    )


async def _read_insurance(
    q: CarQuery, read: Read, families: tuple[Provider, ...], assumptions: Assumptions
) -> Outcome:
    guide = next((p for p in families if p.key == "caredge"), None)
    if not guide or not (targets := guide.targets(q)):
        return None
    target = targets[0]
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return doc
    return _insurance(q, target, doc, guide, assumptions) or failure(
        target, "empty", "No usable model insurance benchmark.", doc
    )


async def _repairpal(q: CarQuery, read: Read, assumptions: Assumptions) -> Outcome:
    assert q.make and q.model
    target = ReadTarget(source=REPAIRPAL.key, url=repairpal_url(q.make, q.model), role="record")
    if not REPAIRPAL.matches(target.url):
        return None
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return doc
    batch = REPAIRPAL.parse(q, target, doc)
    for row in batch.rows:
        if (annual := numeric(row, "maintenance_usd", "USD")) is not None:
            return CostLine(
                name="Maintenance and repairs",
                period_usd=annual * assumptions.years,
                source=row.refs,
                basis="All model years, unscheduled work. Assumes a constant rate.",
            )
    return batch.coverage[0]


async def _age_schedule(q: CarQuery, read: Read, assumptions: Assumptions, age: int) -> Outcome:
    assert q.make and q.model
    if age < 0:
        return None
    target = ReadTarget(source=MAINTENANCE.key, url=maintenance_url(q.make, q.model), role="record")
    if not MAINTENANCE.matches(target.url):
        return None
    doc = await fetch(read, target)
    if isinstance(doc, Coverage):
        return doc
    batch = MAINTENANCE.parse(q, target, doc)
    years = range(age + 1, age + assumptions.years + 1)
    amounts = {
        service_year: (annual, row.refs)
        for row in batch.rows
        if (service_year := numeric(row, "service_year")) in years
        and (annual := numeric(row, "maintenance_usd", "USD")) is not None
    }
    if len(amounts) != len(years):
        return failure(target, "partial", "Annual model schedule does not cover the period.", doc)
    return CostLine(
        name="Maintenance and repairs",
        period_usd=sum((value for value, _ in amounts.values()), Decimal(0)),
        source=tuple(ref for _, refs in amounts.values() for ref in refs),
        basis=f"Sum of model estimates for service years {years.start} to {years.stop - 1}. "
        "Assumes model age tracks years in service. No mileage adjustment.",
    )


async def guide_costs(
    q: CarQuery, read: Read, families: tuple[Provider, ...], assumptions: Assumptions, *, age: int
) -> tuple[tuple[CostLine, ...], tuple[Coverage, ...]]:
    insurance = await _read_insurance(q, read, families, assumptions)
    repair = await _repairpal(q, read, assumptions)
    schedule = None
    if not isinstance(repair, CostLine) and not (
        isinstance(insurance, Coverage) and insurance.status in {"refused", "paywall"}
    ):
        schedule = await _age_schedule(q, read, assumptions, age)
    outcomes = (insurance, repair, schedule)
    return (
        tuple(item for item in outcomes if isinstance(item, CostLine)),
        tuple(item for item in outcomes if isinstance(item, Coverage)),
    )
