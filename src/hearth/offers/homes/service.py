"""Read each site's search page for the asked place, then join and check the homes."""

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import Coverage, ReadTarget, Row
from hearth.offers.cars.read_limits import limit_note
from hearth.offers.cars.source_reads import wall_status
from hearth.offers.homes.addresses import NAMES, NEEDS_CITY, Town, search_address, sources
from hearth.offers.homes.analysis import homes as checked_homes
from hearth.offers.homes.analysis import offer, text
from hearth.offers.homes.contracts import HomeQuery, HomeReport, SourceCount
from hearth.offers.homes.hood import city_query, main_zip, strip_area, with_zip, zip_query
from hearth.offers.homes.pages import Page
from hearth.offers.homes.places import dashed
from hearth.offers.homes.settle import candidates, page_offer, tally
from hearth.offers.homes.sites import hotpads, mlslistings, redfin, rentcom, trulia, zillow, zumper

log = logging.getLogger(__name__)
# First pages of six sites, a neighbourhood's city or ZIP pages, listing pages for a
# feature, then second pages; two per host at most (offer_reads.PublicReads).
_READ_CAP = 10
_CALL_DEADLINE_S = 100.0
_RETRY_S = 5.0
_READ_DEADLINE_S = 55.0
# Sites without ZIP pages: a ZIP is read through its city's page.
_CITY_PAGES = frozenset(("zumper", "rentcom"))
_PARSERS = {
    "redfin": redfin.parse,
    "zillow": zillow.parse,
    "trulia": trulia.parse,
    "hotpads": hotpads.parse,
    "zumper": zumper.parse,
    "mlslistings": mlslistings.parse,
    "rentcom": rentcom.parse,
}
type ReadPage = Callable[[ReadTarget], Awaitable[tuple[Document, PageSnapshot | None]]]
_Status = Literal[
    "ok", "empty", "refused", "paywall", "not_found", "error", "unsupported", "skipped"
]


def _coverage(
    target: ReadTarget,
    status: _Status,
    reason: str,
    doc: Document | None = None,
    total: int | None = None,
    action: str | None = None,
) -> Coverage:
    return Coverage(
        source=target.source,
        url=target.url,
        read_at=doc.fetched_at if doc else None,
        status=status,
        reason=reason,
        human_action=action
        or ("Open this public page in your browser." if status in {"refused", "paywall"} else None),
        source_total=total if total is None or total >= 0 else None,
    )


def _empty_answer(doc: Document) -> bool:
    return doc.ok and doc.http_status == 202 and not doc.markdown.strip()


def landed(doc: Document, expect: str, fallback: str | None) -> tuple[str | None, bool]:
    """Why the landed page is not the asked place's search (or None), and whether it is the
    fallback place's page (a neighbourhood search that landed on its city's page)."""
    path = urlsplit(doc.final_url or doc.url).path
    if path in {"", "/"}:
        return "redirected to the site's home page", False
    title = dashed(doc.title or "")
    if not title or not expect or dashed(expect) in title:
        return None, False
    if fallback and dashed(fallback) in title:
        return None, True
    return f"the page is about another place ({_short(doc.title or '')})", False


def _expected(q: HomeQuery, source: str, town: Town | None) -> str:
    place = q.place
    if place.hood:
        return place.hood
    if place.zip and source not in _CITY_PAGES:
        return place.zip
    return (town[0] if town else place.city) or ""


def _short(title: str) -> str:
    return title if len(title) <= 70 else title[:67] + "..."


def _outcome(  # noqa: PLR0911 - each read outcome has its own coverage record
    q: HomeQuery,
    target: ReadTarget,
    doc: Document,
    snapshot: PageSnapshot | None,
    reading: "Reading",
) -> tuple[Page, Coverage]:
    code = f" (HTTP {doc.http_status})" if doc.http_status else ""
    if note := limit_note(doc):
        reason = doc.meta.get("remembered_refusal") or note.reason
        return Page(()), _coverage(target, note.status, reason, doc, action=note.action)
    if wall := wall_status(doc):
        reason = (
            doc.meta.get("remembered_refusal")
            or doc.error
            or f"Public source refused this read{code}."
        )
        if doc.block and doc.block.kind and doc.block.kind not in reason:
            reason = f"{reason.rstrip('.')} ({doc.block.kind})"
        return Page(()), _coverage(target, wall, reason, doc)
    if not doc.ok or snapshot is None:
        detail = doc.block.kind if doc.block else doc.status
        status: _Status = "not_found" if doc.status == "not_found" else "error"
        return Page(()), _coverage(target, status, f"Public read failed: {detail}{code}.", doc)
    if not doc.markdown.strip():
        # Redfin answered HTTP 202 with an empty page after several reads (2026-11-26).
        return Page(()), _coverage(target, "empty", f"The page was empty{code}.", doc)
    miss, on_fallback = landed(doc, reading.expect, reading.fallback)
    if miss:
        return Page(()), _coverage(target, "not_found", f"Landed on another page: {miss}.", doc)
    try:
        page = _PARSERS[target.source](q, target, doc, snapshot)
    except (ValueError, KeyError, TypeError) as exc:
        log.warning("Housing source %s did not parse (%s)", target.source, type(exc).__name__)
        return Page(()), _coverage(target, "error", "The page's listing data did not parse.", doc)
    if reading.wide or on_fallback:
        page = Page(strip_area(page.rows), page.total, page.next_url)
    if not page.rows:
        return page, _coverage(
            target, "empty", "No listings in the page's own data.", doc, page.total
        )
    return page, _coverage(target, "ok", f"{len(page.rows)} listings read.", doc, page.total)


@dataclass(frozen=True)
class Reading:
    """What the landed page must be about, the page it may be instead, and whether its rows
    are wider than a neighbourhood (a city or ZIP page read for one)."""

    expect: str
    fallback: str | None = None
    wide: bool = False
    how: str = ""


def _town(q: HomeQuery, rows: list[Row]) -> Town | None:
    """The ZIP's city as most of its listings on the other sites state it."""
    named = Counter(
        (city, state)
        for row in rows
        if text(row, "zip") == q.place.zip
        and (city := text(row, "city"))
        and (state := text(row, "state"))
        and len(state) == 2
    )
    return named.most_common(1)[0][0] if named else None


class _Run:
    def __init__(self, q: HomeQuery, read: ReadPage) -> None:
        self.q, self.read = q, read
        self.rows: list[Row] = []
        self.coverage: list[Coverage] = []
        self.pages: dict[str, Page] = {}
        self.answers: list[dict[str, str]] = []
        self.asked: dict[str, str] = {}
        self.reads = 0
        self.deadline = asyncio.get_running_loop().time() + _CALL_DEADLINE_S

    async def one(self, target: ReadTarget, reading: Reading) -> None:
        self.reads += 1
        left = self.deadline - asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(min(_READ_DEADLINE_S, max(left, 0.1))):
                doc, snapshot = await self.read(target)
                if (again := _empty_answer(doc)) and self.reads < _READ_CAP:
                    # Redfin's empty HTTP 202 is a "come back shortly", once (2026-11-26).
                    await asyncio.sleep(_RETRY_S)
                    self.reads += 1
                    doc, snapshot = await self.read(target)
        except TimeoutError:
            self.coverage.append(_coverage(target, "error", "Public read reached its deadline."))
            return
        page, item = await asyncio.to_thread(_outcome, self.q, target, doc, snapshot, reading)
        if again and item.status == "empty":
            reason = f"{item.reason.rstrip('.')}, also on a second read {_RETRY_S:.0f} s later."
            item = item.model_copy(update={"reason": reason})
        self.coverage.append(item)
        self.rows.extend(page.rows)
        self.pages.setdefault(target.source, page)
        if item.status in {"ok", "empty"} and reading.how:
            fell_back = landed(doc, reading.expect, reading.fallback)[1]
            self.asked[target.source] = "city page" if fell_back else reading.how

    async def stage(
        self,
        names: tuple[str, ...],
        town: Town | None,
        q: HomeQuery | None = None,
        reading: Reading | None = None,
    ) -> None:
        q = q or self.q
        targets = []
        for name in names:
            address = search_address(name, q, town)
            if address.url is None:
                placeholder = ReadTarget(source=name, url=_HOMES[name], role="inventory")
                self.coverage.append(
                    _coverage(placeholder, "skipped", f"Not asked: {address.reason}.")
                )
                continue
            targets.append(ReadTarget(source=name, url=address.url, role="inventory"))
        await asyncio.gather(
            *(self.one(t, reading or self.reading(t.source, town)) for t in targets)
        )

    def reading(self, source: str, town: Town | None) -> Reading:
        place = self.q.place
        if place.hood:
            return Reading(place.hood, fallback=place.city, how="neighbourhood page")
        return Reading(_expected(self.q, source, town))

    async def settle_features(self) -> None:
        """Read the cheapest few listing pages when only the feature is left to check."""
        if not self.q.features:
            return
        homes = checked_homes(self.q, tuple({row.key: row for row in self.rows}.values()))
        refused = {c.source for c in self.coverage if c.status in {"refused", "paywall"}}
        picks = candidates(self.q, homes, refused, _READ_CAP - self.reads)
        self.answers = list(await asyncio.gather(*(self._page(row, t) for row, t in picks)))

    async def _page(self, base: Row, target: ReadTarget) -> dict[str, str]:
        self.reads += 1
        left = self.deadline - asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(min(_READ_DEADLINE_S, max(left, 0.1))):
                doc, snapshot = await self.read(target)
        except TimeoutError:
            return {"page": "page refused or empty"}
        row, answers = await asyncio.to_thread(page_offer, self.q, target, doc, snapshot, base)
        if row is not None:
            self.rows.append(row)
        return answers

    async def second_pages(self, town: Town | None) -> None:
        room = _READ_CAP - self.reads
        following = [
            ReadTarget(source=name, url=page.next_url, role="inventory")
            for name, page in self.pages.items()
            if page.next_url and page.total and page.total > len(page.rows)
        ][: max(room, 0)]
        await asyncio.gather(*(self.one(t, self.reading(t.source, town)) for t in following))


_HOMES = {
    "redfin": "https://www.redfin.com/",
    "zillow": "https://www.zillow.com/",
    "trulia": "https://www.trulia.com/",
    "hotpads": "https://hotpads.com/",
    "zumper": "https://www.zumper.com/",
    "rentcom": "https://www.rent.com/",
    "mlslistings": "https://www.mlslistings.com/",
}


async def research_homes(q: HomeQuery, read: ReadPage) -> HomeReport:
    """First pages of every site for the kind (a ZIP's city first where a site needs it)."""
    run = _Run(q, read)
    names = sources(q)
    town = None
    if q.place.hood:
        await _neighbourhood(run, names)
    else:
        first = tuple(n for n in names if q.place.zip is None or n not in NEEDS_CITY)
        await run.stage(first, None)
        town = _town(q, run.rows) if q.place.zip else None
        await run.stage(tuple(n for n in names if n not in first), town)
    await run.settle_features()
    await run.second_pages(town)
    q = run.q
    # A second page can repeat a featured listing of the first.
    rows = tuple({row.key: row for row in run.rows}.values())
    homes = checked_homes(q, rows)
    # Listing pages read for a feature are more offers of homes already counted.
    found = [row for row in rows if not row.key.split("/", 1)[-1].startswith("page-")]
    counts = Counter(row.refs[0].source for row in found)
    inside = Counter(
        row.refs[0].source for home in homes if home.status == "in" for row in home.offers
    )
    window = None
    if q.sold:
        days = sorted(
            d
            for home in homes
            if home.status == "in" and (d := text(offer(home.offers, q.beds), "sold_on"))
        )
        window = (days[0], days[-1]) if days else None
    order = {name: i for i, name in enumerate(NAMES)}
    return HomeReport(
        homes=homes,
        coverage=tuple(sorted(run.coverage, key=lambda c: order.get(c.source, 99))),
        listings=len(found),
        sources=tuple(
            SourceCount(source=s, rows=counts[s], in_bounds=inside[s])
            for s in sorted(counts, key=lambda s: order.get(s, 99))
        ),
        window=window,
        settled=tally(run.answers),
        asked=tuple(sorted(run.asked.items(), key=lambda item: order.get(item[0], 99))),
    )


async def _neighbourhood(run: _Run, names: tuple[str, ...]) -> None:
    """Neighbourhood pages first; a site whose page missed reads its city page; Redfin reads
    the ZIP most of the neighbourhood's listings state. Wider pages' rows count only when
    their own neighbourhood or that ZIP places them inside."""
    q = run.q
    await run.stage(tuple(n for n in names if n != "redfin"), None)
    missed = tuple(
        c.source for c in run.coverage if c.status == "not_found" and c.source != "redfin"
    )
    city = q.place.city or ""
    wide = Reading(city, wide=True, how="city page")
    await run.stage(missed, None, city_query(q), wide)
    zip_code = main_zip(run.rows)
    run.q = with_zip(q, zip_code)
    if "redfin" not in names:
        return
    if zip_code is None:
        target = ReadTarget(source="redfin", url=_HOMES["redfin"], role="inventory")
        reason = "Not asked: no ZIP holds most of the neighbourhood's listings on the other sites."
        run.coverage.append(_coverage(target, "skipped", reason))
        return
    by_zip = Reading(zip_code, wide=True, how=f"ZIP {zip_code} page")
    await run.stage(("redfin",), None, zip_query(q, zip_code), by_zip)
