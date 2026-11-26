"""One model-year query per dataset, sharing Hearth's refusal handling and paced reader."""

import asyncio
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from hearth.cars.contracts import Batch, CarQuery, Coverage, Provider, ReadTarget
from hearth.cars.official.vpic import VPIC
from hearth.cars.problems.analysis import findings, source_notes, year_row
from hearth.cars.problems.complaints import ProductQuery
from hearth.cars.problems.guides import CARCOMPLAINTS, REPAIRPAL
from hearth.cars.problems.investigations import RELEASE, fill_investigations
from hearth.cars.problems.models import ProblemReport, Year
from hearth.cars.problems.projection import project_complaints
from hearth.cars.problems.sources import CAMPAIGNS, COMPLAINTS, OVERVIEW
from hearth.cars.service import CarArgumentError, Read, _coverage, _Queue, host_key
from hearth.models import Document

PROVIDERS: tuple[Provider, ...] = (OVERVIEW, CAMPAIGNS, CARCOMPLAINTS, REPAIRPAL, RELEASE)
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .+\-]{0,49}")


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


async def _years(read: Read, queue: _Queue, q: CarQuery, span: range) -> tuple[Year, ...]:
    rows = []
    for year in span:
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
        rows.append(year_row(year, (overview, complaints, campaigns)))
    return tuple(rows)


async def problem_years(q: CarQuery, read: Read) -> ProblemReport:
    """Compare model years. A VIN is used only for an exact vPIC identity before reading ODI."""
    if q.urls or q.trim:
        raise CarArgumentError("Use make and model, or a VIN, for model-wide problem years.")
    current = datetime.now(ZoneInfo("America/Los_Angeles")).year
    span, focus = _span(q.years, current)
    queue = _Queue(deadline=float("inf"))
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
        official = group.create_task(_years(read, queue, scoped, span))
        guides = [
            group.create_task(_one(scoped, read, queue, provider))
            for provider in (CARCOMPLAINTS, REPAIRPAL)
        ]
    years = official.result()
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
    )
