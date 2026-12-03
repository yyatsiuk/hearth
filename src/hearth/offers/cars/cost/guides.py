"""Read two independent model benchmarks without submitting calculator inputs."""

import re
from collections.abc import Callable
from decimal import Decimal

from hearth.models import Document
from hearth.offers.cars.analysis.evidence import claims, number, numeric
from hearth.offers.cars.contracts import CarQuery, Coverage, Provider, ReadTarget
from hearth.offers.cars.cost.maintenance import MAINTENANCE, maintenance_url
from hearth.offers.cars.cost.models import Assumptions, CostLine
from hearth.offers.cars.cost.prices import REPAIRPAL, repairpal_url
from hearth.offers.cars.cost.reader import failure, fetch
from hearth.offers.cars.model_variants import base_query, guide_note
from hearth.offers.cars.service import Read

type Outcome = CostLine | Coverage | None
type Found = tuple[CarQuery, ReadTarget, Document | Coverage]


async def _read_or_base(
    q: CarQuery, read: Read, target_for: Callable[[CarQuery], ReadTarget | None]
) -> Found | None:
    if (target := target_for(q)) is None:
        return None
    doc = await fetch(read, target)
    base = base_query(q) if isinstance(doc, Coverage) and doc.status == "not_found" else None
    # Guides file most variants (CR-V Hybrid) under the base model: one read of its page.
    if base and (other := target_for(base)):
        return base, other, await fetch(read, other)
    return q, target, doc


def _noted(q: CarQuery, scope: CarQuery, line: CostLine | None) -> CostLine | None:
    if line is None or scope is q or not q.model or (note := guide_note(q.model)) is None:
        return line
    return line.model_copy(update={"basis": f"{note} {line.basis}"})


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
    if not guide or not (found := await _read_or_base(q, read, _first(guide))):
        return None
    scope, target, doc = found
    if isinstance(doc, Coverage):
        return doc
    return _noted(q, scope, _insurance(scope, target, doc, guide, assumptions)) or failure(
        target, "empty", "No usable model insurance benchmark.", doc
    )


def _first(guide: Provider) -> Callable[[CarQuery], ReadTarget | None]:
    return lambda q: next(iter(guide.targets(q)), None)


def _record(
    source: Provider, url: Callable[[str, str], str]
) -> Callable[[CarQuery], ReadTarget | None]:
    def target(q: CarQuery) -> ReadTarget | None:
        if not q.make or not q.model:
            return None
        found = ReadTarget(source=source.key, url=url(q.make, q.model), role="record")
        return found if source.matches(found.url) else None

    return target


async def _repairpal(q: CarQuery, read: Read, assumptions: Assumptions) -> Outcome:
    if not (found := await _read_or_base(q, read, _record(REPAIRPAL, repairpal_url))):
        return None
    scope, target, doc = found
    if isinstance(doc, Coverage):
        return doc
    batch = REPAIRPAL.parse(scope, target, doc)
    for row in batch.rows:
        if (annual := numeric(row, "maintenance_usd", "USD")) is not None:
            line = CostLine(
                name="Maintenance and repairs",
                period_usd=annual * assumptions.years,
                source=row.refs,
                basis="All model years, unscheduled work. Assumes a constant rate.",
            )
            return _noted(q, scope, line)
    return batch.coverage[0]


async def _age_schedule(q: CarQuery, read: Read, assumptions: Assumptions, age: int) -> Outcome:
    if age < 0 or not (
        found := await _read_or_base(q, read, _record(MAINTENANCE, maintenance_url))
    ):
        return None
    scope, target, doc = found
    if isinstance(doc, Coverage):
        return doc
    batch = MAINTENANCE.parse(scope, target, doc)
    years = range(age + 1, age + assumptions.years + 1)
    amounts = {
        service_year: (annual, row.refs)
        for row in batch.rows
        if (service_year := numeric(row, "service_year")) in years
        and (annual := numeric(row, "maintenance_usd", "USD")) is not None
    }
    if len(amounts) != len(years):
        return failure(target, "partial", "Annual model schedule does not cover the period.", doc)
    line = CostLine(
        name="Maintenance and repairs",
        period_usd=sum((value for value, _ in amounts.values()), Decimal(0)),
        source=tuple(ref for _, refs in amounts.values() for ref in refs),
        basis=f"Sum of model estimates for service years {years.start} to {years.stop - 1}. "
        "Assumes model age tracks years in service. No mileage adjustment.",
    )
    return _noted(q, scope, line)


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
