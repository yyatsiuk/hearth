"""Read each site's search page for the asked place, then join and check the homes."""

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Literal
from urllib.parse import urlsplit

from hearth.cars.contracts import Coverage, ReadTarget, Row
from hearth.cars.source_reads import wall_status
from hearth.engine.snapshot import PageSnapshot
from hearth.homes.addresses import NAMES, NEEDS_CITY, Town, search_address, sources
from hearth.homes.analysis import homes as checked_homes
from hearth.homes.analysis import offer, text
from hearth.homes.contracts import HomeQuery, HomeReport, SourceCount
from hearth.homes.pages import Page
from hearth.homes.places import dashed
from hearth.homes.settle import candidates, page_offer, tally
from hearth.homes.sites import hotpads, mlslistings, redfin, rentcom, trulia, zillow, zumper
from hearth.models import Document

log = logging.getLogger(__name__)
_READ_CAP = 8  # first pages of six sites, then at most two second pages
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
) -> Coverage:
    return Coverage(
        source=target.source,
        url=target.url,
        read_at=doc.fetched_at if doc else None,
        status=status,
        reason=reason,
        human_action="Open this public page in your browser."
        if status in {"refused", "paywall"}
        else None,
        source_total=total if total is None or total >= 0 else None,
    )


def _empty_answer(doc: Document) -> bool:
    return doc.ok and doc.http_status == 202 and not doc.markdown.strip()


def landed(q: HomeQuery, target: ReadTarget, doc: Document, town: Town | None) -> str | None:
    """Why the landed page is not the asked place's search, or None when it is."""
    path = urlsplit(doc.final_url or doc.url).path
    if path in {"", "/"}:
        return "redirected to the site's home page"
    title = dashed(doc.title or "")
    place = q.place
    if place.hood:
        name = place.hood
    elif place.zip and target.source not in _CITY_PAGES:
        name = place.zip
    else:
        name = (town[0] if town else place.city) or ""
    if title and name and dashed(name) not in title:
        return f"the page is about another place ({_short(doc.title or '')})"
    return None


def _short(title: str) -> str:
    return title if len(title) <= 70 else title[:67] + "..."


def _outcome(  # noqa: PLR0911 - each read outcome has its own coverage record
    q: HomeQuery,
    target: ReadTarget,
    doc: Document,
    snapshot: PageSnapshot | None,
    town: Town | None,
) -> tuple[Page, Coverage]:
    code = f" (HTTP {doc.http_status})" if doc.http_status else ""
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
    if miss := landed(q, target, doc, town):
        return Page(()), _coverage(target, "not_found", f"Landed on another page: {miss}.", doc)
    try:
        page = _PARSERS[target.source](q, target, doc, snapshot)
    except (ValueError, KeyError, TypeError) as exc:
        log.warning("Housing source %s did not parse (%s)", target.source, type(exc).__name__)
        return Page(()), _coverage(target, "error", "The page's listing data did not parse.", doc)
    if not page.rows:
        return page, _coverage(
            target, "empty", "No listings in the page's own data.", doc, page.total
        )
    return page, _coverage(target, "ok", f"{len(page.rows)} listings read.", doc, page.total)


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
        self.reads = 0
        self.deadline = asyncio.get_running_loop().time() + _CALL_DEADLINE_S

    async def one(self, target: ReadTarget, town: Town | None) -> None:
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
        page, item = await asyncio.to_thread(_outcome, self.q, target, doc, snapshot, town)
        if again and item.status == "empty":
            reason = f"{item.reason.rstrip('.')}, also on a second read {_RETRY_S:.0f} s later."
            item = item.model_copy(update={"reason": reason})
        self.coverage.append(item)
        self.rows.extend(page.rows)
        self.pages.setdefault(target.source, page)

    async def stage(self, names: tuple[str, ...], town: Town | None) -> None:
        targets = []
        for name in names:
            address = search_address(name, self.q, town)
            if address.url is None:
                placeholder = ReadTarget(source=name, url=_HOMES[name], role="inventory")
                self.coverage.append(
                    _coverage(placeholder, "skipped", f"Not asked: {address.reason}.")
                )
                continue
            targets.append(ReadTarget(source=name, url=address.url, role="inventory"))
        await asyncio.gather(*(self.one(t, town) for t in targets))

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
        await asyncio.gather(*(self.one(t, town) for t in following))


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
    first = tuple(n for n in names if q.place.zip is None or n not in NEEDS_CITY)
    await run.stage(first, None)
    town = _town(q, run.rows) if q.place.zip else None
    await run.stage(tuple(n for n in names if n not in first), town)
    await run.settle_features()
    await run.second_pages(town)
    # A second page can repeat a featured listing of the first.
    rows = tuple({row.key: row for row in run.rows}.values())
    homes = checked_homes(q, rows)
    counts = Counter(row.refs[0].source for row in rows)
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
        listings=len(rows),
        sources=tuple(
            SourceCount(source=s, rows=counts[s], in_bounds=inside[s])
            for s in sorted(counts, key=lambda s: order.get(s, 99))
        ),
        window=window,
        settled=tally(run.answers),
    )
