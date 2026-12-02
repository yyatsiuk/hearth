"""One job call: read each source's first page, further pages while room is left, join, then
read the shown postings' own records for the pay their list did not state.

Reads go through the car offers read pool (`daemon/offer_reads.PublicReads`): two at a time,
two per host, spaced, and a refusal remembered for ten minutes across calls. An employer's
board is looked for on Greenhouse, then Ashby, then Lever; the first host that has one is
read, every page of it inside the caps.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime

from hearth.cars.contracts import Coverage, ReadTarget
from hearth.engine.http_first.rescue import cancel_and_join
from hearth.engine.snapshot import PageSnapshot
from hearth.jobs import analysis, levels
from hearth.jobs.contracts import Job, JobQuery, JobReport, Posting
from hearth.jobs.join import join
from hearth.jobs.lines import source_lines
from hearth.jobs.near import closest
from hearth.jobs.notes import notes
from hearth.jobs.outcome import outcome
from hearth.jobs.pages import Found
from hearth.jobs.pricing import Pricing
from hearth.jobs.series import matching_query
from hearth.jobs.sources import BOARD_ORDER, GREENHOUSE_CONTENT, ORDER, SOURCES
from hearth.models import Document

log = logging.getLogger(__name__)
_READ_CAP = 12
_CALL_DEADLINE_S = 100.0
_READ_DEADLINE_S = 50.0
# A further page is only worth starting while a slow read (Indeed took 12 s) can finish.
_MORE_ROOM_S = 25.0
_MORE_PAGES = 4
# Postings left out before their features were looked at.
_BEFORE_FEATURES = frozenset(
    (
        "other titles",
        "other employers",
        "not on the employer's board",
        "closed or gone",
        "elsewhere",
        "remote, not in the place",
        "hybrid, requires office attendance",
        "requires office attendance",
        "place not stated",
        "place not located",
    )
)
type ReadPage = Callable[[ReadTarget], Awaitable[tuple[Document, PageSnapshot | None]]]


async def _read_together(*reads: Awaitable[object]) -> None:
    tasks = [asyncio.ensure_future(read) for read in reads]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        await cancel_and_join(tasks)
        raise


class _Run:
    def __init__(self, q: JobQuery, read: ReadPage, today: date) -> None:
        self.q, self.read, self.today = q, read, today
        self.found: dict[str, list[Found]] = {}
        self.coverage: list[Coverage] = []
        self.waiting: dict[str, str] = {}
        self.extra: dict[str, list[str]] = {}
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
            if key == "greenhouse" and "larger than" in item.reason:
                item = await self._without_descriptions(key, url, item)
            # Only "no board here" moves on; a refusal or a feed too large still found it.
            if item.status != "not_found":
                return

    async def _without_descriptions(self, key: str, url: str, item: Coverage) -> Coverage:
        """A board too large with its descriptions is read again without them."""
        skipped = "Descriptions not read: the board with them is over 24 MB."
        self.coverage[self.coverage.index(item)] = item.model_copy(
            update={"status": "skipped", "reason": skipped}
        )
        self.extra.setdefault(key, []).append("descriptions not read: over 24 MB with them")
        return await self.one(key, url.removesuffix(GREENHOUSE_CONTENT))

    async def first(self, on_board: Callable[[], Awaitable[None]] | None = None) -> None:
        """Every source's first page; `on_board` runs as soon as the board was read."""
        others = [
            (key, url)
            for key, source in SOURCES.items()
            if source.group != "board" and (url := source.address(self.q, self.today))
        ]

        async def board() -> None:
            await self.board()
            if on_board is not None and any(k in self.found for k in BOARD_ORDER):
                await on_board()

        await _read_together(board(), *(self.one(key, url) for key, url in others))

    def _waiting(self, matched: int) -> list[tuple[str, str]]:
        """Sources whose last page names a next one worth reading, boards first."""
        return [
            (key, str(pages[-1].next_url))
            for key, pages in sorted(self.found.items(), key=lambda kv: ORDER[kv[0]])
            if pages[-1].next_url and (SOURCES[key].group == "board" or matched < self.q.limit)
        ]

    async def more(self, matched: int) -> None:
        """Further pages of sources whose last page said there are more, boards first."""
        waiting = self._waiting(matched)
        room = min(_READ_CAP - self.reads, _MORE_PAGES) if self.left() >= _MORE_ROOM_S else 0
        await _read_together(*(self.one(key, url) for key, url in waiting[: max(room, 0)]))

    def leftover(self, matched: int) -> None:
        """Name the next pages still worth reading that the call's caps left unread."""
        for key, _ in self._waiting(matched):
            self.waiting[key] = "the call's read and time caps"


def _board_full(found: Mapping[str, Sequence[Found]]) -> bool:
    pages = next((found[k] for k in BOARD_ORDER if k in found), None)
    if not pages or not any(f.rows for f in pages):
        return False
    read = sum(len(f.rows) for f in pages)
    total = pages[0].total
    return pages[-1].next_url is None and (total is None or read >= total)


def _check(
    q: JobQuery, today: date, found: Mapping[str, Sequence[Found]]
) -> tuple[tuple[tuple[Posting, ...], ...], tuple[Job, ...]]:
    groups = join([p for pages in found.values() for f in pages for p in f.rows])
    return groups, analysis.check(q, groups, today, board=_board_full(found))


def _matched(jobs: tuple[Job, ...]) -> int:
    return sum(1 for j in jobs if j.status == "match")


def _pricing(run: _Run, q: JobQuery) -> tuple[Pricing, Callable[[], Awaitable[None]]]:
    """The call's posting reads, and the hook that starts the board rows' reads early."""

    async def read(target: ReadTarget) -> Document:
        doc, _ = await run.read(target)
        return doc

    pricing = Pricing(read, run.left, q)

    async def early() -> None:
        # Other sites still add pages on this loop while the worker checks the board.
        found = {key: tuple(pages) for key, pages in run.found.items()}
        _, jobs = await asyncio.to_thread(_check, q, run.today, found)
        pricing.start(analysis.ordered(q, [j for j in jobs if j.status == "match"]))

    return pricing, early


async def research(q: JobQuery, read: ReadPage, *, today: date | None = None) -> JobReport:
    run = _Run(q, read, today or datetime.now(UTC).date())
    asked = matching_query(q)
    pricing, early = _pricing(run, asked)
    try:
        await run.first(early)
        groups, jobs = _check(asked, run.today, run.found)
        if any(pages[-1].next_url for pages in run.found.values()):
            await run.more(_matched(jobs))
            groups, jobs = _check(asked, run.today, run.found)
        run.leftover(_matched(jobs))
        matching = analysis.ordered(asked, [j for j in jobs if j.status == "match"])
        priced = await pricing.finish(matching, jobs, run.today)
    except BaseException:
        await cancel_and_join((pricing.early,))
        raise
    matching, jobs = priced.rows, priced.jobs
    return JobReport(
        query=q,
        read=sum(len(g) for g in groups),
        distinct=len(groups),
        matched=len(matching),
        with_pay=sum(1 for j in matching if analysis.pay(j) is not None),
        jobs=matching,
        summary=analysis.summary(matching),
        left_out=analysis.left_out(jobs, priced.dropped),
        sources=source_lines(run.found, run.coverage, matching, ORDER, run.waiting, run.extra),
        coverage=tuple(sorted(run.coverage, key=lambda c: ORDER.get(c.source, 99))),
        notes=notes(q, asked, run.found),
        close=sum(1 for j in matching if j.close),
        near=closest(asked.query, jobs) if not matching else (),
        posting_reads=priced.reads,
        pay_read=priced.priced[0],
        pay_same=priced.priced[1],
        described=_described(asked, jobs),
    )


def _described(q: JobQuery, jobs: tuple[Job, ...]) -> tuple[int, int] | None:
    """With features asked: postings judged on a whole description, of all judged."""
    if not q.features and not levels.asked_kinds(q.query):
        return None
    judged = [j for j in jobs if j.reason not in _BEFORE_FEATURES]
    return sum(1 for j in judged if any(p.described for p in j.postings)), len(judged)
