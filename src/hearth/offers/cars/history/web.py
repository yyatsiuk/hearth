"""Search and read public VIN evidence with a bounded, first-attempt reader."""

import asyncio
import logging
import re
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from hearth.models import Document, Frozen, ScrapeOptions, SearchOptions, SearchResponse
from hearth.offers.cars.contracts import CarQuery, Coverage, Provider, ReadTarget, Row, _public_url
from hearth.offers.cars.history.addresses import PUBLIC_SOURCES, known
from hearth.offers.cars.history.listing_details import listing_detail
from hearth.offers.cars.history.observations import (
    Observation,
    from_row,
    mentioned_vins,
    projection,
    public_page,
    report_link,
    subject_lines,
    visible_lines,
)
from hearth.offers.cars.history.recalls import RecallReader, exact_recalls
from hearth.offers.cars.history.reports import FreeReport, free_report
from hearth.offers.cars.scheduler import _Queue, host_key
from hearth.offers.cars.source_reads import _result, wall_status
from hearth.ports import ScrapeEngine
from hearth.request_context import original_public, request_scope
from hearth.search.health import degraded

type Search = Callable[[str, SearchOptions], Awaitable[SearchResponse]]
type ReadURL = Callable[[str], Awaitable[Document]]

_LOG = logging.getLogger(__name__)
_SPACING_S = 3.0
_PAGE_CAP = 6
_HOST_CAP = 2
_OPTIONS = ScrapeOptions(
    mode="full",
    fresh=True,
    fallback=False,
    browser_recovery=False,
    browser_http=False,
    timeout_s=12,
    include_images=True,
)
_LISTING_PATH = re.compile(r"auction|lot|listing|inventory|/used[/-]|/veh(?:icle)?/", re.I)
_FORM_PATH = re.compile(r"(?:/search|/vin-?check|/vinlookup|/report/?)$", re.I)
_REPORT_PATH = re.compile(r"^/vehiclehistory(?:/|$)", re.I)
_PURCHASE_PATH = re.compile(r"/(?:checkout|purchase|order|pricing)(?:/|$|\.)", re.I)


@dataclass(frozen=True, slots=True)
class HistoryWeb:
    search: Search
    read: ReadURL
    recall: RecallReader


class WebCoverage(Frozen):
    vin_hits: int
    search_results: int
    attempts: int
    pages_read: int
    verified_pages: int
    search_incomplete: bool = False


def public_reader(engine: ScrapeEngine) -> ReadURL:
    async def read(url: str) -> Document:
        def redirect_allowed(other: str) -> bool:
            candidate = public_page(other)
            if not candidate and _REPORT_PATH.match(urlsplit(url).path):
                # A sponsor's original link may redirect to its publisher's visible
                # purchase screen. Admit that GET as evidence, with no follow-up action.
                try:
                    landing = _public_url(other)
                except ValueError:
                    return False
                if host_key(url) in {"carfax.com", "autocheck.com"} and _PURCHASE_PATH.search(
                    urlsplit(landing).path
                ):
                    candidate = landing
            return candidate is not None and host_key(candidate) == host_key(url)

        with request_scope("scrape"), original_public(redirect_allowed):
            return await engine.scrape(url, _OPTIONS)

    return read


async def _search(
    web: HistoryWeb, vin: str, make: str, deadline: float, providers: dict[str, Provider]
) -> tuple[tuple[str, ...], int, int, bool]:
    distinct: dict[str, tuple[int, bool]] = {}
    incomplete = False
    quoted = f'"{vin}"'
    # Without a verified make the exact query is still valid. Search snippets are leads only.
    make = " ".join(re.findall(r"[\w-]+", make)[:5])
    queries = (quoted, f"{quoted} {make}") if make else (quoted,)
    for query in queries:
        try:
            async with asyncio.timeout_at(min(deadline, asyncio.get_running_loop().time() + 10)):
                response = await web.search(query, SearchOptions(max_results=20))
        except (OSError, ValueError, TimeoutError) as error:
            _LOG.info("Public VIN search failed (%s)", type(error).__name__)
            incomplete = True
            continue
        incomplete |= degraded(response) or bool(response.warnings)
        for hit in response.results:
            if not (url := public_page(hit.url)):
                continue
            in_url = mentioned_vins(unquote(url))
            mentions = mentioned_vins(hit.title + " " + hit.snippet)
            exact = vin in (in_url | mentions)
            path = urlsplit(url).path
            # VIN listing/lot paths lead. A VIN report landing page is not a sponsored report.
            rank = 4
            if (
                not _FORM_PATH.search(path)
                and not _REPORT_PATH.match(path)
                and not (in_url and vin not in in_url)
            ):
                if exact and any(provider.matches(url) for provider in providers.values()):
                    rank = -1
                elif _LISTING_PATH.search(path):
                    rank = 0 if exact else 2
                elif exact:
                    rank = 1
            previous, had_vin = distinct.get(url, (4, False))
            distinct[url] = (min(previous, rank), exact or had_vin)
    order = sorted(distinct, key=lambda url: distinct[url][0])
    return (
        tuple(u for u in order if distinct[u][0] < 4),
        sum(exact for _, exact in distinct.values()),
        len(distinct),
        incomplete,
    )


@dataclass(slots=True)
class _Scan:
    web: HistoryWeb
    deadline: float
    seen: set[str]
    stopped: set[str]
    counts: Counter[str]
    started: float | None = None
    coverage: list[Coverage] = field(default_factory=list)

    async def fetch(self, url: str, *, report: bool = False) -> Document | None:
        host = host_key(url)
        # A rejected discovery URL can include a private seller's name in its slug.
        # Include its full path only after we can check the business/vehicle subject.
        citation = url if report else f"https://{urlsplit(url).netloc}/"
        loop = asyncio.get_running_loop()
        if url in self.seen or host in self.stopped or self.counts[host] >= _HOST_CAP:
            return None
        if self.started is not None:
            await asyncio.sleep(max(0, min(self.deadline, self.started + _SPACING_S) - loop.time()))
        if loop.time() >= self.deadline:
            return None
        self.started = loop.time()
        self.seen.add(url)
        self.counts[host] += 1
        try:
            async with asyncio.timeout_at(min(self.deadline, self.started + 15)):
                doc = await self.web.read(url)
        except (OSError, ValueError, TimeoutError) as error:
            _LOG.info("Public VIN page failed (%s)", type(error).__name__)
            self.coverage.append(
                Coverage(
                    source=host,
                    url=citation,
                    read_at=None,
                    status="error",
                    reason="Public read failed or timed out.",
                )
            )
            return None
        wall = wall_status(doc)
        if wall:
            self.stopped.add(host)
        code = f" (HTTP {doc.http_status})" if doc.http_status is not None else ""
        self.coverage.append(
            Coverage(
                source=host,
                url=citation,
                read_at=doc.fetched_at,
                status=wall
                or (
                    doc.status
                    if doc.status not in {"blocked", "login_wall", "consent_wall"}
                    else "refused"
                ),
                reason=f"Public source refused this read{code}."
                if wall
                else f"Public read {doc.status}{code}.",
            )
        )
        return doc


def _project(
    doc: Document, q: CarQuery, vin: str, providers: dict[str, Provider]
) -> tuple[Observation | None, str | None, str | None]:
    if not doc.ok or wall_status(doc) or not (url := public_page(doc.final_url)):
        return None, None, None
    region = subject_lines(doc, vin, q)
    # The specialist adapters also bind subjects in auction tables and publisher-specific
    # headings. A URL-only VIN cannot establish that the page showed this vehicle.
    known = _provider_rows(doc, q, vin, url, providers)
    if not region:
        if len(known) == 1 and vin in mentioned_vins(
            " ".join(line.text for line in visible_lines(doc.markdown))
        ):
            return from_row(known[0]), None, None
        return None, None, None
    generic = projection(doc, region, url)
    if generic is None:
        return None, None, None
    # Existing adapters contribute exact auction and card fields when present.
    if len(known) == 1:
        generic = _enrich(generic, from_row(known[0]))
    if generic.auction:
        return generic, None, None
    detail = listing_detail(region, url)
    return generic, report_link(region, url, vin), public_page(detail) if detail else None


def _provider_rows(
    doc: Document, q: CarQuery, vin: str, url: str, providers: dict[str, Provider]
) -> tuple[Row, ...]:
    from hearth.offers.cars.analysis.evidence import identity, is_vehicle  # noqa: PLC0415

    if not (provider := next((p for p in providers.values() if p.matches(url)), None)):
        return ()
    target = ReadTarget(source=provider.key, url=url, role="detail")
    try:
        batch = _result(q, provider, target, doc.model_copy(update={"url": url, "final_url": url}))
    except ValueError as error:
        _LOG.info("Public VIN provider projection failed (%s)", type(error).__name__)
        return ()
    return tuple(
        row for row in batch.rows if is_vehicle(row) and identity(row, checksum=False) == vin
    )


def _enrich(generic: Observation, normalized: Observation) -> Observation:
    updates = {
        key: value
        for key, value in normalized.model_dump().items()
        if value is not None and getattr(generic, key) is None
    }
    if normalized.date_kind == "auction date":
        updates.update(day=normalized.day, date_kind=normalized.date_kind)
    if normalized.auction:
        seller = generic.seller_type
        if seller in {None, "auction"}:
            seller = normalized.seller_type or "auction"
        updates.update(auction=True, event=normalized.event, seller_type=seller)
        if generic.date_kind == "seen on listing" and not normalized.day:
            updates.update(day=None, date_kind=None)
    updates["salvage_venue"] = generic.salvage_venue or normalized.salvage_venue
    updates["terms"] = normalized.terms
    agrees = generic.miles is None or normalized.miles is None or generic.miles == normalized.miles
    updates["exact_mileage"] = (
        generic.exact_mileage and agrees and (normalized.miles is None or normalized.exact_mileage)
    )
    return generic.model_copy(update=updates)


@dataclass(frozen=True, slots=True)
class WebEvidence:
    pages: tuple[Observation, ...]
    coverage: tuple[Coverage, ...]
    counts: WebCoverage
    reports: tuple[FreeReport, ...]


async def lookup(
    web: HistoryWeb,
    q: CarQuery,
    make: str,
    prior: _Queue,
    providers: dict[str, Provider],
    supplied: Iterable[Document],
    *,
    detail: str | None = None,
) -> WebEvidence:
    vin = q.vin
    assert vin is not None
    loop = asyncio.get_running_loop()
    deadline = min(prior.deadline, loop.time() + 75)
    providers = {key: p for key, p in providers.items() if key in PUBLIC_SOURCES}
    urls, hits, search_results, incomplete = await _search(web, vin, make, deadline, providers)
    previous = await asyncio.to_thread(known, vin, providers)
    leads = tuple(target.url for target in previous)
    # Put proven addresses ahead of general-search candidates. A generated VIN detail
    # is a lower-priority lead, behind sourced listings but ahead of decoder pages.
    direct = (detail,) if detail else ()
    pending = deque(dict.fromkeys((*leads, *urls[:4], *direct, *urls[4:])))
    scan = _Scan(
        web,
        deadline,
        prior.seen,
        prior.stopped,
        prior.counts,
        started=max(prior.started.values(), default=None),
    )
    seen: dict[str, Observation] = {}
    sponsored: dict[str, str] = {}
    verified = readable = 0
    for supplied_doc in supplied:
        if record := _observe(supplied_doc, q, vin, providers, seen, sponsored, pending):
            seen[record.ref.url] = record
    while pending and len(scan.coverage) < _PAGE_CAP:
        url = pending.popleft()
        if url in sponsored:
            continue
        doc = await scan.fetch(url)
        if doc and doc.ok and not wall_status(doc):
            readable += 1
            if record := _observe(doc, q, vin, providers, seen, sponsored, pending):
                verified += 1
                seen[record.ref.url] = record
                scan.coverage[-1] = scan.coverage[-1].model_copy(update={"url": record.ref.url})
    attempts = len(scan.coverage)
    reports = []
    for url, listing in sponsored.items():
        doc = await scan.fetch(url, report=True)
        if doc is not None:
            item = free_report(doc, url, listing, vin)
            # A report company refused this public read. Site coverage already records it.
            if not item.status.startswith("refused"):
                reports.append(item)
            if item.status == "paywall":
                scan.stopped.add(host_key(url))
                scan.coverage[-1] = scan.coverage[-1].model_copy(
                    update={
                        "status": "paywall",
                        "reason": "Sponsored link reached a purchase screen.",
                    }
                )
    counts = WebCoverage(
        vin_hits=hits,
        search_results=search_results,
        attempts=attempts,
        pages_read=readable,
        verified_pages=verified,
        search_incomplete=incomplete,
    )
    return WebEvidence(tuple(seen.values()), tuple(scan.coverage), counts, tuple(reports))


def _observe(
    doc: Document,
    q: CarQuery,
    vin: str,
    providers: dict[str, Provider],
    seen: dict[str, Observation],
    sponsored: dict[str, str],
    pending: deque[str],
) -> Observation | None:
    record, report, detail = _project(doc, q, vin, providers)
    if record and record.ref.url not in seen:
        if report:
            sponsored.setdefault(report, record.ref.url)
        if detail:
            pending.appendleft(detail)
        return record
    return None


__all__ = ["HistoryWeb", "WebCoverage", "WebEvidence", "exact_recalls", "lookup", "public_reader"]
