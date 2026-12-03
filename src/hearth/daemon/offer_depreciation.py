"""Fitted depreciation for one model year, or a per-year table over a range of model years."""

import asyncio
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from zoneinfo import ZoneInfo

from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.reply_protocol import Reply
from hearth.engine.http_first.rescue import cancel_and_join
from hearth.offers.cars.analysis.depreciation_table import (
    MILES_PER_YEAR,
    YearRow,
    YearTable,
    assumed_miles,
    year_table,
)
from hearth.offers.cars.analysis.market_model import (
    DepreciationProjection,
    MarketModel,
    project_depreciation,
)
from hearth.offers.cars.analysis.variant_level import with_level
from hearth.offers.cars.contracts import CarQuery, Provider, _exact_json
from hearth.offers.cars.cost import bind_cost_reader
from hearth.offers.cars.cost.market import Market, market_curve
from hearth.offers.cars.cost.models import Vehicle
from hearth.offers.cars.cost.reader import READS_S, REPLY_S, ReadSet, finished
from hearth.offers.cars.cost.variant_depreciation import VariantFit
from hearth.offers.cars.service import CarArgumentError
from hearth.ports import ScrapeEngine

_HORIZON = 5
_RANGE_YEARS = 11
_CAVEAT = "Estimates use current asking prices for older cars."
_ASSUMED = f"{MILES_PER_YEAR:,} mi per year of age (assumed)"


def exact_point(bounds: tuple[int | None, int | None] | None) -> int | None:
    return bounds[0] if bounds and bounds[0] == bounds[1] else None


def default_years(current: int) -> tuple[int, int]:
    """The six latest model years at least one year old: a buyer asking what a model loses a
    year names none (2026-11-26)."""
    return current - 6, current - 1


def _year_now() -> int:
    return datetime.now(ZoneInfo("America/Los_Angeles")).year


def _span(q: CarQuery) -> tuple[int, int]:
    low, high = q.years or (None, None)
    if low is None or high is None or not q.make or not q.model:
        raise CarArgumentError("Depreciation needs make, model and one model year or a range.")
    if q.miles and exact_point(q.miles) is None:
        raise CarArgumentError("Supply one exact mileage, or none to assume 12,000 mi a year.")
    if high - low >= _RANGE_YEARS:
        # One fit reads the newest year and the ten before it (cost.market.market_curve).
        raise CarArgumentError(f"A depreciation range covers at most {_RANGE_YEARS} model years.")
    return low, high


async def _market(
    q: CarQuery, engine: ScrapeEngine, families: tuple[Provider, ...], *, newest: int, horizon: int
) -> Market | str:
    """One fit over the model years up to `newest`, or the line saying it did not finish."""
    year_now = datetime.now(ZoneInfo("America/Los_Angeles")).year
    start = asyncio.get_running_loop().time()
    # The same call deadline as ownership cost: reads stop at READS_S, the reply by REPLY_S.
    read = ReadSet(
        PublicReads().wrap(bind_cost_reader(engine, q, families=families)),
        deadline=start + READS_S,
    )
    assert q.make and q.model
    vehicle = Vehicle(year=newest, make=q.make, model=q.model)
    task = asyncio.create_task(
        market_curve(q, vehicle, read, families=families, year=year_now, horizon=horizon)
    )
    try:
        await asyncio.wait((task,), timeout=REPLY_S)
    except asyncio.CancelledError:
        await cancel_and_join((task,))
        raise
    late: list[str] = []
    market = finished(task, Market(), late, "Listings")
    return " ".join(late) if late else market


def _unfitted(q: CarQuery, label: str, market: Market) -> Reply | None:
    if not market.fit:
        return Reply(
            text=f"No fitted asking-price model for {label} {q.make} {q.model}. "
            f"{len(market.points)} exact-mileage cars observed; "
            "at least 25 and a 20,000 mi span needed.",
            failed=True,
        )
    variant = market.variant
    if variant is not None and variant.level is None:
        return Reply(
            text=f"No price level for {label} {q.make} {q.model}: {variant.cars} cars observed "
            f"among {market.fit.sample_size} {variant.base}; at least 5 needed.",
            failed=True,
        )
    return None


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


def _sources(market: Market) -> tuple[str, ...]:
    return tuple(f"{ref.source} · <{ref.url}>" for ref in market.fit_sources[:4])


def _single(q: CarQuery, year: int, market: Market, *, json_output: bool) -> Reply:
    model, variant = market.fit, market.variant
    assert model is not None
    supplied = exact_point(q.miles)
    miles = assumed_miles(year, datetime.now(ZoneInfo("America/Los_Angeles")).year, supplied)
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
        data: dict[str, object] = {
            "now": asdict(now),
            "years": {str(n): asdict(p) if p else None for n, p in future.items()},
            "sources": tuple(ref.model_dump(mode="python") for ref in market.fit_sources),
        }
        return Reply(text=_exact_json(data | ({} if supplied else {"assumed_miles": miles})))
    odometer = f"{miles:,} mi" if supplied is not None else f"{miles:,} mi at {_ASSUMED}"
    details = [
        f"{year} {q.make} {q.model} · {odometer} · 12,000 mi/year",
        f"Expected ask now ${now.expected_now:,.0f} · {now.sample_size} cars · "
        f"{now.typical_error:.1%} typical error",
        *(
            f"After {n} {'year' if n == 1 else 'years'} · "
            + (f"${p.expected_future:,.0f}" if p else "outside the observed sample")
            for n, p in future.items()
        ),
        *now.unapplied,
        *_level_note(model, variant),
        _CAVEAT,
        *_sources(market),
    ]
    return Reply(text="\n".join(details))


def _cell(row: YearRow) -> tuple[str, str]:
    if row.expected is None:
        return row.note, "—"
    drop = (
        f"${row.drop_usd:,.0f} ({row.drop_pct:.1%})"
        if row.drop_usd is not None and row.drop_pct is not None
        else "—"
    )
    return f"${row.expected:,.0f}", drop


def _table_lines(table: YearTable) -> list[str]:
    lines = [
        "| Model year | Miles | Expected ask now | Drop to next older year | Cars |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in table.rows:
        ask, drop = _cell(row)
        lines.append(f"| {row.year} | {row.miles:,} | {ask} | {drop} | {row.cars} |")
    if table.average_usd is not None and table.average_pct is not None:
        steps = f"{table.steps} one-year {'step' if table.steps == 1 else 'steps'}"
        lines.append(
            f"Average drop per year · ${table.average_usd:,.0f} ({table.average_pct:.1%}) "
            f"over {steps}"
        )
    else:
        lines.append("Average drop per year · not available (fewer than two priced years in a row)")
    return lines


def _range(q: CarQuery, years: tuple[int, int], market: Market, *, json_output: bool) -> Reply:
    model, variant = market.fit, market.variant
    assert model is not None
    level = variant.level if variant is not None else None
    supplied = exact_point(q.miles)
    table = year_table(
        model,
        years,
        datetime.now(ZoneInfo("America/Los_Angeles")).year,
        miles=supplied,
        trim=q.trim,
        cars=Counter(point.year for point in market.points),
        factor=level.factor if level is not None else 1.0,
    )
    failed = all(row.expected is None for row in table.rows)
    basis = _ASSUMED if supplied is None else f"{supplied:,} mi for every year (supplied)"
    if json_output:
        data = {
            "miles_basis": basis,
            "sample_size": model.sample_size,
            "typical_error": model.residuals.typical_error,
            "years": tuple(asdict(row) for row in table.rows),
            "average_drop_usd": table.average_usd,
            "average_drop_pct": table.average_pct,
            "steps": table.steps,
            "sources": tuple(ref.model_dump(mode="python") for ref in market.fit_sources),
        }
        return Reply(text=_exact_json(data), failed=failed)
    head = (
        f"{years[0]}-{years[1]} {q.make} {q.model} · {basis} · one fit · "
        f"{model.sample_size} cars · {model.residuals.typical_error:.1%} typical error"
    )
    lines = [
        head,
        *_table_lines(table),
        *table.unapplied,
        *_level_note(model, variant),
        _CAVEAT,
        *_sources(market),
    ]
    return Reply(text="\n".join(lines), failed=failed)


async def depreciation_reply(
    q: CarQuery, engine: ScrapeEngine, families: tuple[Provider, ...], *, json_output: bool
) -> Reply:
    assumed = q.years is None
    if assumed:
        q = q.model_copy(update={"years": default_years(_year_now())})
    reply = await _fitted(q, engine, families, json_output=json_output)
    if not assumed or json_output:
        return reply
    low, high = _span(q)
    note = f"Model years {low}-{high}: none were given, so the six latest at least a year old."
    return reply.model_copy(update={"text": f"{note}\n{reply.text}"})


async def _fitted(
    q: CarQuery, engine: ScrapeEngine, families: tuple[Provider, ...], *, json_output: bool
) -> Reply:
    low, high = _span(q)
    horizon = max(_HORIZON, high - low)
    market = await _market(q, engine, families, newest=high, horizon=horizon)
    if isinstance(market, str):
        return Reply(text=market, failed=True)
    label = str(low) if low == high else f"{low}-{high}"
    if refusal := _unfitted(q, label, market):
        return refusal
    if low == high:
        return _single(q, low, market, json_output=json_output)
    return _range(q, (low, high), market, json_output=json_output)
