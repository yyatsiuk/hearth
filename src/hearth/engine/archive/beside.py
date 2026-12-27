"""Look for a copy while the recovery browser still waits for the site's check.

The two ran one after the other. Of 12 refused pages traced on 2026-12-26, 11 waited 8 s for a
check that did not pass and only then asked the archive, which took 1.9 to 5.8 s more, or 15.3 s
when the copy had to be rendered. The live page is still preferred: the recovery browser keeps
its whole time, and its reading is the answer whenever it has one, also when a copy is in hand.
A copy that needs Chrome waits for the recovery to end, so it never takes a tab from it. A search
the archive did not answer is made again then, so no copy is lost by having asked early.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

from hearth.egress.context import RouteTrace, current_trace
from hearth.engine.archive import routes
from hearth.engine.result import ScrapeResult
from hearth.models import Document
from hearth.reading.request_budget import current_budget, request_deadline
from hearth.reading.steps import uncounted
from hearth.reading.timing import timing_scope


class RecoveryEnd:
    """What a search beside a recovery waits for before it uses Chrome or asks a second time."""

    def __init__(self, deadline: float) -> None:
        self._deadline = deadline
        self._budget, self._timing = current_budget.get(), timing_scope.get()
        self._reached = asyncio.Event()

    @property
    def reached(self) -> bool:
        return self._reached.is_set()

    def reach(self) -> None:
        self._reached.set()

    async def wait(self) -> float:
        """The read's deadline as it is then; from here its own clock runs in this task too."""
        await self._reached.wait()
        current_budget.set(self._budget)
        timing_scope.set(self._timing)
        return request_deadline(self._deadline)


class CopyBeside:
    """One copy search in its own task. `after` gives its result once the recovery failed."""

    def __init__(
        self,
        search: Callable[[float, RecoveryEnd], Awaitable[ScrapeResult]],
        deadline: float,
        failed: ScrapeResult,
    ) -> None:
        self._search = search
        self._failed = failed
        self._recovery = RecoveryEnd(deadline)
        trace = current_trace.get()
        self._trace = RouteTrace(trace.primary, trace.partition) if trace else None
        self.task = asyncio.create_task(self._run(request_deadline(deadline)))

    async def _run(self, ends: float) -> ScrapeResult:
        # This task's own context. Its waits for the archive must not pause the clock the
        # recovery runs on, and its steps and routes count only if its result is used.
        current_budget.set(None)
        timing_scope.set(None)
        current_trace.set(self._trace)

        with uncounted():
            return await self._search(ends, self._recovery)

    def answers_for(self, document: Document) -> bool:
        """Whether the search was made for this verdict; a recovery can bring another one."""
        return _verdict(document) == _verdict(self._failed.document)

    async def after(self, failed: ScrapeResult) -> ScrapeResult:
        """The copy, or `failed`, which is what the recovery left."""
        self._recovery.reach()
        found = await self.task
        if self._trace and (trace := current_trace.get()):
            trace.include(self._trace)
        if found.document.ok:
            return found
        if routes.SKIPPED in found.document.diagnostics.warnings:
            return replace(failed, document=routes.skipped(failed.document))
        return failed


def _verdict(document: Document) -> tuple[str, str]:
    return document.status, document.block.kind if document.block else ""
