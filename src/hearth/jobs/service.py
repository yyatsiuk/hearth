"""One job call: read each source's first page, further pages while room is left, then join.

Reads go through the car offers read pool (`daemon/offer_reads.PublicReads`): two at a time,
two per host, spaced, and a refusal remembered for ten minutes across calls. An employer's
board is looked for on Greenhouse, then Ashby, then Lever; the first host that has one is
read, every page of it inside the caps.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime

from hearth.cars.contracts import Coverage, ReadTarget
from hearth.engine.snapshot import PageSnapshot
from hearth.jobs import analysis
from hearth.jobs.contracts import Job, JobQuery, JobReport, SourceLine
from hearth.jobs.join import join
from hearth.jobs.outcome import outcome
from hearth.jobs.pages import Found
from hearth.jobs.pay import yearly_text
from hearth.jobs.sources import BOARD_ORDER, ORDER, SOURCES
from hearth.models import Document

log = logging.getLogger(__name__)
_READ_CAP = 12
_CALL_DEADLINE_S = 100.0
_READ_DEADLINE_S = 50.0
# A further page is only worth starting while a slow read (Indeed took 12 s) can finish.
_MORE_ROOM_S = 25.0
_MORE_PAGES = 4
type ReadPage = Callable[[ReadTarget], Awaitable[tuple[Document, PageSnapshot | None]]]


class _Run:
    def __init__(self, q: JobQuery, read: ReadPage, today: date) -> None:
        self.q, self.read, self.today = q, read, today
        self.found: dict[str, list[Found]] = {}
        self.coverage: list[Coverage] = []
        self.reads = 0
        self.deadline = asyncio.get_running_loop().time() + _CALL_DEADLINE_S

    def left(self) -> float:
        return self.deadline - asyncio.get_running_loop().time()

    async def one(self, key: str, url: str) -> Coverage:
        self.reads += 1
        target = ReadTarget(source=key, url=url, role="inventory")
        try:
            async with asyncio.timeout(min(_READ_DEADLINE_S, max(self.left(), 0.1))):
                doc, snapshot = await self.read(target)
        except TimeoutError:
            item = Coverage(
                source=key,
                url=url,
                read_at=None,
                status="error",
                reason="Read reached its deadline.",
            )
            self.coverage.append(item)
            return item
        found, item = await asyncio.to_thread(outcome, self.q, SOURCES[key], target, doc, snapshot)
        self.coverage.append(item)
        if found is not None:
            self.found.setdefault(key, []).append(found)
        return item

    async def board(self) -> None:
        for key in BOARD_ORDER:
            url = SOURCES[key].address(self.q, self.today)
            if url is None:
                return
            item = await self.one(key, url)
            # Only "no board here" moves on; a refusal or a feed too large still found it.
            if item.status != "not_found":
                return

    async def first(self) -> None:
        others = [
            (key, url)
            for key, source in SOURCES.items()
            if source.group != "board" and (url := source.address(self.q, self.today))
        ]
        await asyncio.gather(self.board(), *(self.one(key, url) for key, url in others))

    async def more(self, matched: int) -> None:
        """Further pages of sources whose last page said there are more, boards first."""
        waiting = [
            (key, pages[-1].next_url)
            for key, pages in sorted(self.found.items(), key=lambda kv: ORDER[kv[0]])
            if pages[-1].next_url and (SOURCES[key].group == "board" or matched < self.q.limit)
        ]
        room = min(_READ_CAP - self.reads, _MORE_PAGES)
        if not waiting or room <= 0 or self.left() < _MORE_ROOM_S:
            return
        await asyncio.gather(*(self.one(key, str(url)) for key, url in waiting[:room]))


def _board_full(run: _Run) -> bool:
    pages = next((run.found[k] for k in BOARD_ORDER if k in run.found), None)
    if not pages or not any(f.rows for f in pages):
        return False
    read = sum(len(f.rows) for f in pages)
    total = pages[0].total
    return pages[-1].next_url is None and (total is None or read >= total)


def _notes(q: JobQuery, run: _Run) -> tuple[str, ...]:
    notes = []
    if "greenhouse" in run.found:
        notes.append(
            "Greenhouse's board feed states no pay; pay on its postings comes from job sites "
            "that list the same posting."
        )
    if q.min_pay is not None:
        notes.append(
            f"Pay floor {yearly_text(q.min_pay)} a year, met by the top of a stated range; "
            "hourly pay counts 2,080 hours a year."
        )
    return tuple(notes)


async def research(q: JobQuery, read: ReadPage, *, today: date | None = None) -> JobReport:
    today = today or datetime.now(UTC).date()
    run = _Run(q, read, today)
    await run.first()
    board = _board_full(run)
    groups = join([p for pages in run.found.values() for f in pages for p in f.rows])
    jobs = analysis.check(q, groups, today, board=board)
    if any(f.next_url for pages in run.found.values() for f in pages[-1:]):
        await run.more(sum(1 for j in jobs if j.status == "match"))
        board = _board_full(run)
        groups = join([p for pages in run.found.values() for f in pages for p in f.rows])
        jobs = analysis.check(q, groups, today, board=board)
    matching = analysis.ordered(q, [j for j in jobs if j.status == "match"])
    return JobReport(
        query=q,
        read=sum(len(g) for g in groups),
        distinct=len(groups),
        matched=len(matching),
        with_pay=sum(1 for j in matching if analysis.pay(j) is not None),
        jobs=matching,
        summary=analysis.summary(matching),
        left_out=analysis.left_out(jobs),
        sources=_sources(run, matching),
        coverage=tuple(sorted(run.coverage, key=lambda c: ORDER.get(c.source, 99))),
        notes=_notes(q, run),
    )


def _sources(run: _Run, matching: tuple[Job, ...]) -> tuple[SourceLine, ...]:
    matched = Counter(p.source for job in matching for p in job.postings)
    lines = []
    for key in sorted(run.found, key=lambda k: ORDER[k]):
        pages = run.found[key]
        read = len({p.url for f in pages for p in f.rows})
        lines.append(
            SourceLine(
                source=key, read=read, matched=matched[key], total=pages[0].total, pages=len(pages)
            )
        )
    return tuple(lines)
