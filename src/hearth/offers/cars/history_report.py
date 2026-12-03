"""Compose default vehicle history from bounded first-attempt reads on one shared queue."""

import asyncio
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from hearth.models import Document
from hearth.offers.cars.analysis.evidence import identity as vehicle_vin
from hearth.offers.cars.analysis.evidence import is_vehicle, refs
from hearth.offers.cars.analysis.fair_subject import missing, resolve_fair
from hearth.offers.cars.analysis.subjects import inventory
from hearth.offers.cars.contracts import (
    Batch,
    CarArgumentError,
    CarQuery,
    Claim,
    Provider,
    Read,
    ReadTarget,
    Row,
    Topic,
)
from hearth.offers.cars.history.addresses import PUBLIC_SOURCES, known, listing_lookup, remember
from hearth.offers.cars.history.display import GAPS, MENUS, HistoryReport, render_history
from hearth.offers.cars.history.flags import ExpectedPrice, evidence_flags
from hearth.offers.cars.history.observations import Observation, from_row
from hearth.offers.cars.history.pages import ARCHIVE_DIRECTORY, HistoryPage
from hearth.offers.cars.history.recalls import RecallLookup
from hearth.offers.cars.history.subject import history_subject
from hearth.offers.cars.history.summary import identity, official_lines, vehicle_lines
from hearth.offers.cars.history.timeline import insights, timeline
from hearth.offers.cars.history.values import past_auction, val, values
from hearth.offers.cars.history.web import HistoryWeb, exact_recalls, lookup
from hearth.offers.cars.inventory_hints import InventoryHint
from hearth.offers.cars.inventory_hints import lookup as inventory_hint
from hearth.offers.cars.official.common import history_target
from hearth.offers.cars.official.economy_catalog import catalog_target
from hearth.offers.cars.official.investigations import ARCHIVE_URL, CATALOG_URL
from hearth.offers.cars.official.overview import overview_url
from hearth.offers.cars.scheduler import _CALL_DEADLINE_S, _Queue, _stage
from hearth.offers.cars.source_reads import _explicit
from hearth.offers.cars.vin import join_vin

__all__ = ["history_report", "render_history"]

_PACIFIC = ZoneInfo("America/Los_Angeles")


def _vehicles(batches: Iterable[Batch]) -> tuple[Row, ...]:
    return tuple(row for b in batches for row in b.rows if is_vehicle(row))


def _vin(row: Row) -> str | None:
    return vehicle_vin(row, checksum=False)


def _model(q: CarQuery, row: Row | None) -> CarQuery | None:
    if row:
        f = values(row)
        year = f.get("year")
        make, model = val(f, "make"), val(f, "model")
        if not (year and isinstance(year.value, int) and make and model):
            return None
        lo, hi = q.years or (None, None)
        if (
            (q.make and q.make.casefold() != make.casefold())
            or (q.model and q.model.casefold() != model.casefold())
            or (lo and year.value < lo)
            or (hi and year.value > hi)
        ):
            return None
        return CarQuery(
            kind="history",
            make=make,
            model=model,
            trim=val(f, "trim") or None,
            years=(year.value, year.value),
        )
    if q.make and q.model and q.years and not (q.vin or q.urls):
        return q
    return None


def _official(
    scope: CarQuery, identity_row: Row | None, providers: dict[str, Provider]
) -> tuple[ReadTarget, ...]:
    fields = values(identity_row) if identity_row else {}
    result: list[ReadTarget] = []
    topic: Topic
    for source, topic in (("nhtsa", "recalls"), ("nhtsa", "complaints"), ("epa", "economy")):
        if source not in providers:
            continue
        sub = scope.model_copy(update={"kind": "facts", "topic": topic, "trim": None})
        if topic == "economy":
            sub = sub.model_copy(update={"trim": val(fields, "trim") or scope.trim})
            observations = identity_row.claims if identity_row else ()
            result.append(history_target(sub, catalog_target(observations)))
        else:
            result.extend(history_target(sub, t) for t in providers[source].targets(sub))
    if "nhtsa" in providers and (
        url := overview_url(scope, val(fields, "body"), val(fields, "drivetrain"))
    ):
        result.append(history_target(scope, ReadTarget(source="nhtsa", url=url, role="record")))
    return tuple(result)


def _report_row(key: str, notes: list[Claim]) -> Row:
    sources = tuple(dict.fromkeys(ref for c in notes for ref in c.refs))
    return Row(key=key, kind="record", refs=sources, claims=tuple(dict.fromkeys(notes)))


def _public_claims(
    model_rows: list[Row], entries: tuple[Observation, ...], recall: RecallLookup | None
) -> list[Claim]:
    facts = [
        c.model_copy(update={"value": str(c.value).removesuffix(" · VIN repair status unknown")})
        if c.field == "recalls"
        else c
        for row in model_rows
        for c in row.claims
    ]
    facts.extend(
        Claim(field="public_vehicle_observation", value=entry.event, unit=None, refs=(entry.ref,))
        for entry in entries
    )
    if recall and recall.open_count is not None:
        facts.append(
            Claim(
                field="vin_open_recall_count",
                value=recall.open_count,
                unit="count",
                refs=(recall.ref,),
            )
        )
    return facts


@dataclass(frozen=True, slots=True)
class _Reads:
    read: Read
    providers: dict[str, Provider]
    queue: _Queue
    batches: list[Batch] = field(default_factory=list)
    documents: list[Document] | None = None

    async def capture(self, target: ReadTarget) -> Document:
        doc = await self.read(target)
        if self.documents is not None and target.source in PUBLIC_SOURCES:
            self.documents.append(doc)
        return doc

    async def stage(self, q: CarQuery, targets: Iterable[ReadTarget]) -> tuple[Batch, ...]:
        result = await _stage(q, self.capture, self.queue, self.providers, tuple(targets))
        self.batches.extend(result)
        return result

    async def vehicles(self, q: CarQuery, targets: Iterable[ReadTarget]) -> tuple[Row, ...]:
        pages = _vehicles(await self.stage(q, targets))
        return tuple(r for r in pages if q.vin is None or _vin(r) == q.vin)


async def _subject(q: CarQuery, reads: _Reads) -> tuple[str | None, tuple[Row, ...], Row | None]:
    public = {k: p for k, p in reads.providers.items() if k in PUBLIC_SOURCES}
    hint = (
        await asyncio.to_thread(inventory_hint, q.urls[0]) if q.urls and len(q.urls) == 1 else None
    )
    targets = (
        _explicit(q, public)
        if q.urls and (not hint or any(p.matches(q.urls[0]) for p in public.values()))
        else ()
    )
    if targets and not q.vin and inventory(targets[0]):
        return None, (), None
    # A check of one listing reads that listing's own page; a remembered card only stands in
    # when the page yields no vehicle (it used to replace the read and lose the page's badges).
    batches = await reads.stage(q, targets)
    pages = _vehicles(batches)
    # The first supplied page anchors a URL-only query, even when a provider canonicalizes its URL.
    first = _vehicles(batches[:1])
    if not first and hint:
        first = await _inventory_subject(q, reads, hint)
        pages = first + pages
        if not first and q.urls and any(p.matches(q.urls[0]) for p in public.values()):
            pages = first = _vehicles(await reads.stage(q, _explicit(q, public)))
    if not q.vin and len(first) > 1:
        raise CarArgumentError("Several vehicles on the first page. Supply a VIN or one listing.")
    vin = q.vin or (_vin(first[0]) if first else None)
    if vin and join_vin(vin):
        vehicles = tuple(r for r in pages if _vin(r) == vin)
        known_urls = await asyncio.to_thread(known, vin, public) if reads.documents is None else ()
        distinct = (t for t in known_urls if t.url not in reads.queue.seen)
        vehicles += await reads.vehicles(q.model_copy(update={"vin": vin, "urls": None}), distinct)
    else:
        vehicles = tuple(r for r in first[:1] if _vin(r) == vin)
    # An unjoinable listing supplies its own identity; never attach a different source's
    # decode (even ErrorCode 0) to that observed chassis.
    if vin and "vpic" in reads.providers and (not vehicles or join_vin(vin)):
        decode = CarQuery(kind="facts", topic="decode", vin=vin)
        batch = await reads.stage(decode, reads.providers["vpic"].targets(decode))
        decoded = next((r for b in batch for r in b.rows if _vin(r) == vin), None)
    else:
        decoded = None
    return vin, vehicles, decoded


async def _inventory_subject(q: CarQuery, reads: _Reads, hint: InventoryHint) -> tuple[Row, ...]:
    # The stored address is a lead. Use a fresh card and require the requested listing link.
    scope = CarQuery(
        kind="listings",
        make=hint.make,
        model=hint.model,
        years=(hint.year, hint.year),
        zip=hint.zip,
    )
    batches = await reads.stage(scope, (hint.target,))
    match = resolve_fair(q.model_copy(update={"price_usd": None}), None, batches)
    return (match,) if match.key != "caller/subject" else ()


async def _discover(q: CarQuery, reads: _Reads, vehicles: tuple[Row, ...]) -> tuple[Row, ...]:
    if not q.vin or not join_vin(q.vin):
        return vehicles
    if not q.urls and not vehicles and (p := reads.providers.get("truecar")):
        url = listing_lookup(q.vin)
        if url and p.matches(url):
            vehicles += await reads.vehicles(q, (ReadTarget(source=p.key, url=url, role="detail"),))
            if not vehicles and (hint := await asyncio.to_thread(inventory_hint, url)):
                # The remembered address is a lead. Require a new card with this VIN.
                vehicles = await _inventory_subject(
                    q.model_copy(update={"urls": (url,)}), reads, hint
                )
    return vehicles


def _same_model(row: Row, subject: Row) -> bool:
    observed, expected = values(row), values(subject)
    keys = ("year", "make", "model")
    # Spellings differ only in spaces and hyphens: Autotrader "F150", the VIN decode "F-150".
    return all(_name_key(val(observed, k)) == _name_key(val(expected, k)) for k in keys)


def _name_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


async def _verified_vehicles(
    vehicles: tuple[Row, ...], source: Row | None, providers: dict[str, Provider]
) -> tuple[tuple[Row, ...], list[str]]:
    matching = tuple(r for r in vehicles if not source or _same_model(r, source))
    notes = []
    for vehicle in vehicles:
        if vehicle not in matching:
            ref = vehicle.refs[0]
            day = ref.read_at.astimezone(_PACIFIC).date()
            notes.append(
                f"{ref.source} {day} · conflicting vehicle identity. Listing or lot omitted."
            )
    if matching:
        await asyncio.to_thread(remember, matching, providers)
    return matching, notes


def _nonconflicting_documents(
    documents: Iterable[Document], vehicles: tuple[Row, ...], source: Row | None
) -> tuple[Document, ...]:
    conflicting = {
        ref.url for row in vehicles if source and not _same_model(row, source) for ref in row.refs
    }
    return tuple(
        doc for doc in documents if doc.url not in conflicting and doc.final_url not in conflicting
    )


async def _past(
    q: CarQuery, reads: _Reads, vehicles: tuple[Row, ...], *, directory_only: bool = False
) -> tuple[Row, ...]:
    if not q.vin or not join_vin(q.vin) or any(past_auction(r) for r in vehicles):
        return vehicles
    leads = []
    if p := reads.providers.get("autoauctionhistory"):
        leads.append(ReadTarget(source=p.key, url=ARCHIVE_DIRECTORY, role="inventory"))
    if not directory_only and (cab := reads.providers.get("cars_bids")):
        # The confirmed Cars & Bids public search form accepts a single term.
        url = "https://carsandbids.com/search?q=" + q.vin.lower()
        if cab.matches(url):
            leads.append(ReadTarget(source=cab.key, url=url, role="inventory"))
    for target in leads:
        if target.url in reads.queue.seen:
            continue
        results = await reads.stage(q, (target,))
        found = tuple(r for r in _vehicles(results) if _vin(r) == q.vin)
        if not found:
            found = await reads.vehicles(q, (t for b in results for t in b.followups))
        if found:
            return (*vehicles, *found)
    return vehicles


async def _model_facts(scope: CarQuery, vehicle: Row | None, reads: _Reads) -> tuple[Batch, ...]:
    main = await reads.stage(scope, _official(scope, vehicle, reads.providers))
    followups = await reads.stage(scope, (t for b in main for t in b.followups))
    if "nhtsa" in reads.providers and not any(
        c.field == "investigations_count" for b in main for r in b.rows for c in r.claims
    ):
        inv = scope.model_copy(update={"kind": "facts", "topic": "investigations"})
        targets = tuple(
            history_target(inv, ReadTarget(source="nhtsa", url=url, role="record"))
            for url in (CATALOG_URL, ARCHIVE_URL)
        )
        followups += await reads.stage(scope, targets)
    return main + followups


def _years(scope: CarQuery | None, limit: int) -> tuple[int, ...]:
    if not scope or not scope.years:
        return ()
    lo, hi = scope.years
    if lo is None or hi is None:
        raise CarArgumentError("Supply a model year or a closed model-year range.")
    return tuple(range(lo, min(hi, lo + limit - 1) + 1))


async def _model_rows(
    scope: CarQuery | None, years: tuple[int, ...], decoded: Row | None, reads: _Reads, limit: int
) -> tuple[list[Row], list[str]]:
    notes = []
    rows = []
    omitted = list(years)
    for year in years:
        assert scope is not None
        sub = scope.model_copy(update={"years": (year, year), "urls": None, "vin": None})
        facts = official_lines(await _model_facts(sub, decoded, reads), limit)
        if facts:
            rows.append(_report_row(f"{year} {scope.make} {scope.model}", facts))
            omitted.remove(year)
    if omitted:
        notes.append("Model-year checks unverified for " + ", ".join(map(str, omitted)) + ".")
    if scope and scope.years and years and years[-1] != scope.years[1]:
        notes.append(f"Years beyond {years[-1]} omitted by --limit.")
    return rows, notes


async def history_report(
    q: CarQuery,
    read: Read,
    *,
    families: tuple[Provider, ...],
    web: HistoryWeb | None = None,
    expected_price: ExpectedPrice | None = None,
    on_subject: Callable[[Row | None], None] | None = None,
) -> HistoryReport:
    providers: dict[str, Provider] = {
        p.key: HistoryPage(p) if p.key in PUBLIC_SOURCES else p for p in families
    }
    queue = _Queue(deadline=asyncio.get_running_loop().time() + _CALL_DEADLINE_S)
    reads = _Reads(read, providers, queue, documents=[] if web else None)
    vin, vehicles, decoded = await _subject(q, reads)
    selected = q.model_copy(update={"vin": vin})
    open_web = web if vin and join_vin(vin) else None
    vehicles = await _discover(selected, reads, vehicles)
    if not open_web and not decoded and not vehicles:
        vehicles = await _past(selected, reads, vehicles)
    source = decoded or next(iter(vehicles), None)
    scope = _model(q, source)
    years = _years(scope, q.limit)
    if (q.vin or q.urls) and source and not scope and (q.make or q.model or q.years):
        raise CarArgumentError("Vehicle identity conflicts with the supplied make, model or year.")
    notes = []
    if q.urls and not vehicles:
        notes.append("Supplied page did not establish a matching vehicle.")
    if vin and not decoded:
        notes.append("vPIC identity unverified.")
    early = history_subject(
        source, tuple(r for r in vehicles if source and _same_model(r, source)), ()
    )
    if on_subject and early is not None and not missing(early):
        on_subject(early)
    public = recall = None
    if open_web and vin:
        make = val(values(source), "make") if source else q.make or ""
        documents = _nonconflicting_documents(reads.documents or (), vehicles, source)
        public = await lookup(open_web, selected, make, queue, providers, documents)
    else:
        vehicles = await _past(selected, reads, vehicles, directory_only=True)
    if not open_web:
        vehicles = await _past(selected, reads, vehicles)
    vehicles, identity_notes = await _verified_vehicles(vehicles, source, providers)
    notes.extend(identity_notes)
    pages = public.pages if public else ()
    page_urls = {p.ref.url for p in pages}
    entries = (
        timeline(
            (*pages, *(from_row(r) for r in vehicles if r.refs and r.refs[0].url not in page_urls))
        )
        if public
        else ()
    )
    subject = history_subject(source, vehicles, entries)
    if on_subject:
        on_subject(subject)
    if open_web and vin:
        recall = await exact_recalls(open_web.recall, vin)
    rows, model_notes = await _model_rows(scope, years, subject or source, reads, q.limit)
    notes.extend(model_notes)
    if vin or q.urls:
        data = (
            _public_claims(rows, entries, recall)
            if public
            else [*(c for row in rows for c in row.claims), *vehicle_lines(vehicles, vin)]
        )
        if source:
            data.insert(0, identity(source))
        rows = [_report_row(vin or "vehicle", data)] if data else []
    if not years:
        notes.append("Model-year checks need a verified year, make and model.")
    return HistoryReport(
        rows=tuple(rows),
        coverage=tuple(c for b in reads.batches for c in b.coverage)
        + (public.coverage if public else ()),
        vin=vin,
        subject=subject,
        unchecked=GAPS if vin or q.urls else "",
        paid_menus=MENUS if vin or q.urls else (),
        notes=tuple(notes),
        eligible=len(rows),
        shown=len(rows),
        excluded=(),
        sources=refs(rows),
        web=public.counts if public else None,
        timeline=entries,
        timeline_notes=tuple(
            sorted(
                (
                    *insights(entries),
                    *evidence_flags(
                        entries,
                        model_year=years[0] if len(years) == 1 else None,
                        expected_price=expected_price,
                    ),
                ),
                key=lambda note: -note.priority,
            )
        ),
        free_reports=public.reports if public else (),
        recall=recall,
    )
