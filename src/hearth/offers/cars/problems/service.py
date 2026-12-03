"""One model-year query per dataset, sharing Hearth's refusal handling and paced reader."""

import asyncio
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from hearth.models import Document
from hearth.offers.cars.contracts import (
    Batch,
    CarArgumentError,
    CarQuery,
    Coverage,
    Provider,
    Read,
    ReadTarget,
)
from hearth.offers.cars.official.vpic import VPIC
from hearth.offers.cars.problems.analysis import findings, source_notes, year_row
from hearth.offers.cars.problems.bulletins import BULLETINS, BulletinQuery
from hearth.offers.cars.problems.complaints import ProductQuery
from hearth.offers.cars.problems.guides import CARCOMPLAINTS, REPAIRPAL
from hearth.offers.cars.problems.investigations import RELEASE, fill_investigations
from hearth.offers.cars.problems.models import ProblemReport, Year
from hearth.offers.cars.problems.projection import project_complaints
from hearth.offers.cars.problems.sources import CAMPAIGNS, COMPLAINTS, OVERVIEW
from hearth.offers.cars.scheduler import _Queue, host_key
from hearth.offers.cars.source_reads import _coverage

PROVIDERS: tuple[Provider, ...] = (
    OVERVIEW,
    CAMPAIGNS,
    CARCOMPLAINTS,
    REPAIRPAL,
    RELEASE,
    BULLETINS,
)
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .+\-]{0,49}")
MAX_YEARS = 12
# Each model year needs its vehicle overview, complaints and recalls from this one host.
_SERIES_HOST = "api.nhtsa.gov"
_SERIES_READS = 3
_VIN_YEARS = 3  # a decoded VIN's model year and the year either side
_DEADLINE = "call deadline"


def _span(bounds: tuple[int | None, int | None] | None, current: int) -> tuple[range, int | None]:
    low, high = bounds or (None, None)
    if low is not None and low == high:
        return range(max(1886, low - 1), min(current + 2, low + 1) + 1), low
    if high is None:
        high = max(current, low or current)
    if low is None:
        low = max(1886, high - 9)
    return range(low, high + 1), None


async def _one(q: CarQuery, read: Read, queue: _Queue, provider: Provider) -> Batch:
    targets = provider.targets(q)
    if not targets:
        return Batch(rows=(), coverage=())
    (target,) = targets
    host = host_key(target.url)
    if host in queue.stopped:
        return _coverage(target, "skipped", "Publisher already refused a read.")

    async def projected(request: ReadTarget) -> Document:
        doc = await read(request)
        return await asyncio.to_thread(project_complaints, doc)

    return await queue.read(
        q, projected if provider is COMPLAINTS else read, provider, target, host
    )


def _current_year() -> int:
    return datetime.now(ZoneInfo("America/Los_Angeles")).year


def _requested(q: CarQuery, current: int) -> tuple[range, int | None]:
    span, focus = _span(q.years, current)
    # With a VIN the years only bound the decoded year, which selects three years itself.
    if not q.vin and len(span) > MAX_YEARS:
        raise CarArgumentError(f"Problem years cover at most {MAX_YEARS} model years per call.")
    return span, focus


def read_budget(q: CarQuery, *, view: str | None = None) -> dict[str, int]:
    """One official read per model year per data set; other hosts keep the general cap."""
    years = _VIN_YEARS if q.vin else len(_requested(q, _current_year())[0])
    extra = 1 if q.vin or (q.years and q.years[0] == q.years[1]) else years
    return {_SERIES_HOST: _SERIES_READS * years + (extra if view is None else 0)}


def _stopped(queue: _Queue) -> str | None:
    if asyncio.get_running_loop().time() >= queue.deadline:
        return _DEADLINE
    return "NHTSA refused" if _SERIES_HOST in queue.stopped else None


def _cut(queue: _Queue, batches: tuple[Batch, ...]) -> str | None:
    # A year whose reads the deadline stopped is reported as not reached, never as unknown.
    late = asyncio.get_running_loop().time() >= queue.deadline
    lost = any(c.status in {"error", "skipped"} for b in batches for c in b.coverage)
    return _DEADLINE if late and lost else None


async def _years(
    read: Read, queue: _Queue, q: CarQuery, span: range, focus: int | None, *, bulletins: bool
) -> tuple[tuple[Year, ...], tuple[int, ...], str | None]:
    rows: list[Year] = []
    for index, year in enumerate(span):
        if reason := _stopped(queue):
            return tuple(rows), tuple(span[index:]), reason
        batches = await _year(read, queue, q, year)
        if reason := _cut(queue, batches):
            return tuple(rows), tuple(span[index:]), reason
        result = year_row(year, batches)
        if bulletins and (focus is None or year == focus) and result.communications:
            ids = [c.value for r in batches[0].rows for c in r.claims if c.field == "vehicle_id"]
            if len(ids) == 1 and isinstance(ids[0], int):
                query = BulletinQuery(
                    **(q.model_dump() | {"years": (year, year)}),
                    vehicle_id=ids[0],
                    component=result.top[0].name if result.top else "",
                )
                records = await _one(query, read, queue, BULLETINS)
                result = result.model_copy(
                    update={
                        "bulletins": records.rows,
                        "coverage": (*result.coverage, *records.coverage),
                    }
                )
        rows.append(result)
    return tuple(rows), (), None


async def _year(read: Read, queue: _Queue, q: CarQuery, year: int) -> tuple[Batch, Batch, Batch]:
    scoped = q.model_copy(update={"years": (year, year)})
    overview = await _one(scoped, read, queue, OVERVIEW)
    claims = [c for r in overview.rows for c in r.claims]
    fields = {c.field: c.value for c in claims}
    lookup = fields.get("lookup_model")
    subject = (
        ProductQuery.model_validate(
            scoped.model_dump()
            | {
                "lookup_model": lookup,
                "product_models": tuple(c.value for c in claims if c.field == "product_model"),
            }
        )
        if isinstance(lookup, str)
        else scoped
    )
    complaints = await _one(subject, read, queue, COMPLAINTS)
    campaigns = await _one(scoped, read, queue, CAMPAIGNS)
    return overview, complaints, campaigns


async def problem_years(
    q: CarQuery, read: Read, *, deadline: float | None = None, view: str | None = None
) -> ProblemReport:
    """Compare model years. A VIN is used only for an exact vPIC identity before reading ODI.

    No model year is started at or after `deadline` (event-loop time); those are reported.
    """
    if q.urls or q.trim:
        raise CarArgumentError("Use make and model, or a VIN, for model-wide problem years.")
    current = _current_year()
    span, focus = _requested(q, current)
    queue = _Queue(deadline=float("inf") if deadline is None else deadline)
    make, model = q.make, q.model
    identity = Batch(rows=(), coverage=())
    if q.vin:
        decode = CarQuery(kind="facts", topic="decode", vin=q.vin, make=make, model=model)
        identity = await _one(decode, read, queue, VPIC)
        if not identity.rows:
            return ProblemReport(
                make=make,
                model=model,
                focus=None,
                years=(),
                median=None,
                fewest=(),
                findings=(),
                notes=(),
                coverage=identity.coverage,
            )
        fields = {c.field: c.value for c in identity.rows[0].claims}
        year = int(fields["year"])
        if q.years and not (q.years[0] or 1886) <= year <= (q.years[1] or current + 2):
            raise CarArgumentError("The decoded VIN is outside the requested years.")
        make, model = str(fields["make"]), str(fields["model"])
        span, focus = _span((year, year), current)
    if not make or not model or not all(_MODEL.fullmatch(v) for v in (make, model)):
        raise CarArgumentError("Supply a make and model supported by the NHTSA model-year API.")
    scoped = CarQuery(
        kind="facts", topic="complaints", make=make, model=model, years=(span.start, span.start)
    )
    # Separate hosts can progress independently. Each host has exactly one sequential reader.
    async with asyncio.TaskGroup() as group:
        official = group.create_task(
            _years(read, queue, scoped, span, focus, bulletins=view is None)
        )
        guides = [
            group.create_task(_one(scoped, read, queue, provider))
            for provider in (CARCOMPLAINTS, REPAIRPAL)
        ]
    years, unreached, reason = official.result()
    archive_coverage: tuple[Coverage, ...] = ()
    if "api.nhtsa.gov" not in queue.stopped:
        years, archive_coverage = await fill_investigations(scoped, read, years)
    supplements = tuple(task.result() for task in guides)
    middle, fewest, standout = findings(years)
    return ProblemReport(
        make=make,
        model=model,
        focus=focus,
        years=years,
        median=middle,
        fewest=fewest,
        findings=standout,
        notes=source_notes(supplements),
        coverage=identity.coverage
        + archive_coverage
        + tuple(c for b in supplements for c in b.coverage),
        unreached=unreached,
        unreached_reason=reason,
    )
