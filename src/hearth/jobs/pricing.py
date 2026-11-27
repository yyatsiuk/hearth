"""The posting reads of one call: the board's rows as soon as the board is read, the rest after
the job sites.

Measured on `--employer Stripe` (2026-11-26, 47 s): the board's own data took 2.4 s and 0.7 s
to parse, the job sites were done at 11.2 s, and the eight posting pages on stripe.com took
35.4 s, three seconds apart on that host, starting only after the job sites. The board's rows
are known at 6 s, so their pages are read from then on, beside the job sites. The cap of 8
reads holds across both rounds, and no host is asked faster than before.
"""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence

from hearth.cars.contracts import Coverage, ReadTarget
from hearth.jobs import analysis, posting_apply, posting_pay
from hearth.jobs.contracts import Job, JobQuery
from hearth.jobs.posting_pay import Body, Want
from hearth.models import Document

type ReadDoc = Callable[[ReadTarget], Awaitable[Document]]


class Pricing:
    def __init__(self, read: ReadDoc, left: Callable[[], float], q: JobQuery) -> None:
        self.read, self.left, self.q = read, left, q
        self.wants: list[Want] = []
        self.bodies: dict[str, Body] = {}
        self.coverage: list[Coverage] = []
        self.early: asyncio.Task[None] | None = None

    async def _read(self, wants: Sequence[Want]) -> None:
        bodies, coverage = await posting_pay.read_bodies(wants, self.read, self.left)
        self.bodies.update(bodies)
        self.coverage.extend(coverage)

    def start(self, matching: Sequence[Job]) -> None:
        """Begin reading the board rows' own postings while the job sites are still read."""
        wants = posting_pay.wanted(matching, self.q.limit)
        if wants and self.early is None:
            self.wants.extend(wants)
            self.early = asyncio.create_task(self._read(wants))

    async def finish(
        self, matching: tuple[Job, ...]
    ) -> tuple[tuple[Job, ...], tuple[Coverage, ...], tuple[int, int], Counter[str]]:
        """The rows after every read, the reads, rows priced (own, same figures), rows left out."""
        started = list(self.wants)
        done = {w.group or w.key for w in started}
        rest = [
            w for w in posting_pay.wanted(matching, self.q.limit) if (w.group or w.key) not in done
        ]
        rest = rest[: max(posting_pay.READS - len(started), 0)]
        self.wants.extend(rest)
        await asyncio.gather(*(t for t in (self.early,) if t is not None), self._read(rest))
        if not self.wants:
            return matching, (), (0, 0), Counter()
        kept, dropped, priced = posting_apply.apply(matching, self.wants, self.bodies, self.q)
        return analysis.ordered(self.q, kept), tuple(self.coverage), priced, dropped
