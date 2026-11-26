"""Public replies for ownership cost, problem years and fitted depreciation."""

import asyncio
from dataclasses import asdict
from datetime import datetime
from zoneinfo import ZoneInfo

from hearth.cars import problems
from hearth.cars.analysis.market_model import (
    DepreciationProjection,
    MarketModel,
    project_depreciation,
)
from hearth.cars.analysis.variant_level import with_level
from hearth.cars.contracts import CarQuery, Provider, _exact_json
from hearth.cars.cost import Assumptions, bind_cost_reader, ownership_cost, render_cost
from hearth.cars.cost.market import Market, market_curve
from hearth.cars.cost.models import Vehicle
from hearth.cars.cost.reader import READS_S, REPLY_S, ReadSet, finished
from hearth.cars.cost.variant_depreciation import VariantFit
from hearth.cars.reader import PublicReader
from hearth.cars.service import CarArgumentError
from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.reply_protocol import Reply
from hearth.ports import ScrapeEngine

PROBLEM_BUDGET_S = 360
# No new model year starts after this; the rest of the budget covers the dated release.
PROBLEM_SERIES_S = 240
_TOPIC_METHODS = {"ownership_cost", "problems", "depreciation"}


def model_topic(q: CarQuery, *, legacy: bool = False) -> bool:
    return q.topic in _TOPIC_METHODS and not (legacy and q.topic == "depreciation")


def _point(bounds: tuple[int | None, int | None] | None) -> int | None:
    return bounds[0] if bounds and bounds[0] == bounds[1] else None


async def _cost(
    q: CarQuery,
    engine: ScrapeEngine,
    families: tuple[Provider, ...],
    *,
    json_output: bool,
    legacy: bool,
) -> Reply:
    mileage = _point(q.miles)
    if q.miles and mileage is None:
        subject = "annual mileage" if legacy else "the current odometer"
        raise CarArgumentError(f"Supply one exact mileage for {subject}.")
    annual = mileage if legacy and mileage is not None else 12_000
    read = PublicReads().wrap(bind_cost_reader(engine, q, families=families))
    report = await ownership_cost(
        q,
        read,
        families=families,
        assumptions=Assumptions(years=q.limit, miles_per_year=annual),
        odometer_miles=None if legacy else mileage,
    )
    text = (
        _exact_json(report.model_dump(mode="python"))
        if json_output
        else await asyncio.to_thread(render_cost, report)
    )
    return Reply(text=text, failed=not any(case.lines for case in report.cases))


def _problem_reads(q: CarQuery) -> PublicReads:
    # The paced model-year series needs one official read per year and data set.
    return PublicReads(host_caps=problems.read_budget(q))


async def _problem(
    q: CarQuery,
    engine: ScrapeEngine,
    families: tuple[Provider, ...],
    *,
    json_output: bool,
    view: str | None = None,
) -> Reply:
    reads = _problem_reads(q)
    read = PublicReader(engine, q, families=(*families, *problems.PROVIDERS))
    deadline = asyncio.get_running_loop().time() + PROBLEM_SERIES_S
    try:
        async with asyncio.timeout(PROBLEM_BUDGET_S):
            report = await problems.problem_years(q, reads.wrap(read), deadline=deadline)
    except TimeoutError:
        return Reply(
            text="Problem-years reads did not finish before the call deadline.", failed=True
        )
    return Reply(
        text=report.model_dump_json() if json_output else problems.render_problems(report, view),
        failed=not report.has_counts,
    )


def _projected(
    model: MarketModel,
    variant: VariantFit | None,
    year: int,
    miles: int,
    trim: str | None,
    years: int,
) -> DepreciationProjection | None:
    """A variant label takes the base model's slope at the variant's own price level."""
    found = project_depreciation(model, year, miles, trim, years=years, miles_per_year=12_000)
    level = variant.level if variant is not None else None
    return with_level(found, level) if found is not None and level is not None else found


def _level_note(model: MarketModel, variant: VariantFit | None) -> tuple[str, ...]:
    if variant is None or variant.level is None:
        return ()
    level = variant.level
    return (
        f"Age and mileage slope from {model.sample_size} {variant.base} cars; price level "
        f"from {level.cars} {variant.label} cars ({level.factor - 1:+.0%}).",
    )


async def _depreciation(
    q: CarQuery, engine: ScrapeEngine, families: tuple[Provider, ...], *, json_output: bool
) -> Reply:
    year, miles = _point(q.years), _point(q.miles)
    if year is None or miles is None or not q.make or not q.model:
        raise CarArgumentError("Depreciation needs make, model, one model year and exact mileage.")
    year_now = datetime.now(ZoneInfo("America/Los_Angeles")).year
    start = asyncio.get_running_loop().time()
    # The same call deadline as ownership cost: reads stop at READS_S, the reply by REPLY_S.
    read = ReadSet(
        PublicReads().wrap(bind_cost_reader(engine, q, families=families)),
        deadline=start + READS_S,
    )
    vehicle = Vehicle(year=year, make=q.make, model=q.model)
    task = asyncio.create_task(market_curve(q, vehicle, read, families=families, year=year_now))
    await asyncio.wait((task,), timeout=REPLY_S)
    late: list[str] = []
    market = finished(task, Market(), late, "Listings")
    if late:
        return Reply(text=" ".join(late), failed=True)
    if not market.fit:
        return Reply(
            text=f"No fitted asking-price model for {year} {q.make} {q.model}. "
            f"{len(market.points)} exact-mileage cars observed; "
            "at least 25 and a 20,000 mi span needed.",
            failed=True,
        )
    model, variant = market.fit, market.variant
    if variant is not None and variant.level is None:
        return Reply(
            text=f"No price level for {year} {q.make} {q.model}: {variant.cars} cars observed "
            f"among {model.sample_size} {variant.base}; at least 5 needed.",
            failed=True,
        )
    now = _projected(model, variant, year, miles, q.trim, 0)
    if now is None:
        return Reply(
            text=f"Subject is outside the observed model years "
            f"{model.year_bounds[0]}-{model.year_bounds[1]} or mileage "
            f"{model.mileage_bounds[0]:,}-{model.mileage_bounds[1]:,} mi.",
            failed=True,
        )
    future = {n: _projected(model, variant, year, miles, q.trim, n) for n in range(1, 6)}
    if json_output:
        text = _exact_json(
            {
                "now": asdict(now),
                "years": {str(n): asdict(p) if p else None for n, p in future.items()},
                "sources": tuple(ref.model_dump(mode="python") for ref in market.fit_sources),
            }
        )
    else:
        details = [
            f"{year} {q.make} {q.model} · {miles:,} mi · 12,000 mi/year",
            f"Expected ask now ${now.expected_now:,.0f} · {now.sample_size} cars · "
            f"{now.typical_error:.1%} typical error",
            *(
                f"After {n} {'year' if n == 1 else 'years'} · "
                + (f"${p.expected_future:,.0f}" if p else "outside the observed sample")
                for n, p in future.items()
            ),
            *now.unapplied,
            *_level_note(model, variant),
            "Estimates use current asking prices for older cars.",
            *(f"{ref.source} · <{ref.url}>" for ref in market.fit_sources[:4]),
        ]
        text = "\n".join(details)
    return Reply(text=text)


async def model_reply(
    q: CarQuery,
    engine: ScrapeEngine,
    families: tuple[Provider, ...],
    *,
    json_output: bool,
    legacy: bool = False,
    view: str | None = None,
) -> Reply:
    if q.topic == "ownership_cost":
        return await _cost(q, engine, families, json_output=json_output, legacy=legacy)
    if q.topic == "problems":
        return await _problem(q, engine, families, json_output=json_output, view=view)
    return await _depreciation(q, engine, families, json_output=json_output)
