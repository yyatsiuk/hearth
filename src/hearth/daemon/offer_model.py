"""Public replies for ownership cost, problem years and fitted depreciation."""

import asyncio

from hearth.daemon.offer_depreciation import depreciation_reply, exact_point
from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.reply_protocol import Reply
from hearth.offers.cars import problems
from hearth.offers.cars.contracts import CarQuery, Provider, _exact_json
from hearth.offers.cars.cost import Assumptions, bind_cost_reader, ownership_cost, render_cost
from hearth.offers.cars.reader import PublicReader
from hearth.offers.cars.service import CarArgumentError
from hearth.ports import ScrapeEngine

PROBLEM_BUDGET_S = 360
# No new model year starts after this; the rest of the budget covers the dated release.
PROBLEM_SERIES_S = 240
_TOPIC_METHODS = {"ownership_cost", "problems", "depreciation"}


def model_topic(q: CarQuery, *, legacy: bool = False) -> bool:
    return q.topic in _TOPIC_METHODS and not (legacy and q.topic == "depreciation")


async def _cost(
    q: CarQuery,
    engine: ScrapeEngine,
    families: tuple[Provider, ...],
    *,
    json_output: bool,
    legacy: bool,
) -> Reply:
    mileage = exact_point(q.miles)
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


def _problem_reads(q: CarQuery, view: str | None = None) -> PublicReads:
    # The paced model-year series needs one official read per year and data set.
    return PublicReads(host_caps=problems.read_budget(q, view=view))


async def _problem(
    q: CarQuery,
    engine: ScrapeEngine,
    families: tuple[Provider, ...],
    *,
    json_output: bool,
    view: str | None = None,
) -> Reply:
    reads = _problem_reads(q, view)
    read = PublicReader(engine, q, families=(*families, *problems.PROVIDERS))
    deadline = asyncio.get_running_loop().time() + PROBLEM_SERIES_S
    try:
        async with asyncio.timeout(PROBLEM_BUDGET_S):
            report = await problems.problem_years(q, reads.wrap(read), deadline=deadline, view=view)
    except TimeoutError:
        return Reply(
            text="Problem-years reads did not finish before the call deadline.", failed=True
        )
    return Reply(
        text=report.model_dump_json() if json_output else problems.render_problems(report, view),
        failed=not report.has_counts,
    )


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
    return await depreciation_reply(q, engine, families, json_output=json_output)
