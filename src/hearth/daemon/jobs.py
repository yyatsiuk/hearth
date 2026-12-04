"""Owned crawl tasks with immutable progress snapshots and bounded retention."""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from hearth.config import Settings
from hearth.crawl.run import CrawlContext, CrawlScope, SiteReader, crawl_site
from hearth.egress.errors import EgressUnavailable
from hearth.models import BlockInfo, CrawlReport, CrawlResult, Diagnostics, Document
from hearth.output.paths import allowed_roots, resolve_output
from hearth.output.render import write_index
from hearth.ports import ScrapeEngine
from hearth.tools.requests import CrawlRequest

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Job:
    result: CrawlResult
    finished: float | None = None
    error: str | None = None


class JobFailed(RuntimeError):
    pass


class Jobs:
    def __init__(
        self,
        engine: ScrapeEngine,
        reader: SiteReader,
        settings: Settings,
        *,
        operation: Callable[[], AbstractAsyncContextManager[None]] = nullcontext,
    ) -> None:
        self._engine, self._reader, self._settings = engine, reader, settings
        self._operation = operation
        self._jobs: dict[str, Job] = {}
        self._scopes: dict[str, CrawlScope] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    @property
    def running(self) -> int:
        return sum(not task.done() for task in self._tasks.values())

    def prune(self) -> None:
        expired = [
            key
            for key, job in self._jobs.items()
            if job.finished is not None and time.monotonic() - job.finished >= 3600
        ]
        for key in expired:
            del self._jobs[key]
            self._tasks.pop(key, None)
            self._scopes.pop(key, None)

    def start(self, request: CrawlRequest) -> str:
        self.prune()
        roots = allowed_roots(request.cwd, self._settings)
        directory = Path(request.cwd) / request.out_dir
        destination = resolve_output(directory, roots)
        job_id = uuid.uuid4().hex
        result = CrawlResult(
            job_id=job_id, done=False, root=request.url, out_dir=str(destination), queued=1
        )
        self._jobs[job_id] = Job(result)
        context = CrawlContext(
            reader=self._reader,
            roots=roots,
            job_id=job_id,
            workers=self._settings.crawl.workers,
            progress=lambda result: self._update(job_id, result),
            scope_seen=lambda scope: self._scopes.__setitem__(job_id, scope),
        )
        self._tasks[job_id] = asyncio.create_task(self._run(request, context, destination))
        return job_id

    def _update(self, job_id: str, result: CrawlResult) -> None:
        self._jobs[job_id] = Job(result)

    async def _run(self, request: CrawlRequest, context: CrawlContext, directory: Path) -> None:
        try:
            async with self._operation():
                result = await crawl_site(
                    self._engine,
                    request.url,
                    directory,
                    request.options,
                    context=context,
                    overwrite=request.overwrite,
                )
            self._jobs[context.job_id] = Job(result, finished=time.monotonic())
        except asyncio.CancelledError:
            raise
        except EgressUnavailable as exc:
            await self._route_failure(context, exc)
        except Exception as exc:
            # Background failures must stay observable after the originating request ends.
            logger.error(
                {
                    "operation": "diagnostic",
                    "event": "crawl_failed",
                    "job_id": context.job_id,
                    "reason": type(exc).__name__,
                }
            )
            old = self._jobs[context.job_id]
            self._jobs[context.job_id] = Job(
                old.result.model_copy(update={"done": True}),
                finished=time.monotonic(),
                error=f"{type(exc).__name__}: {exc}",
            )

    async def _route_failure(self, context: CrawlContext, error: EgressUnavailable) -> None:
        old = self._jobs[context.job_id].result
        failure = Document(
            url=old.root,
            final_url=old.root,
            status="error",
            error=str(error),
            fetched_at=datetime.now(UTC),
            diagnostics=Diagnostics(egress=error.route),
            block=BlockInfo(
                kind="egress_unavailable",
                evidence=str(error),
                suggestion="Restore the configured proxy route and its credentials, then retry.",
            ),
        )
        result = old.model_copy(update={"done": True, "queued": 0, "failure": failure})
        self._jobs[context.job_id] = Job(result, finished=time.monotonic())
        logger.warning("Crawl stopped: egress_unavailable on route %s", error.route)
        try:
            assert context.roots is not None  # Jobs always supplies its confined output roots.
            await asyncio.to_thread(write_index, result, context.roots)
        except (OSError, ValueError):
            logger.warning("Crawl failure index could not be saved for job %s", context.job_id)

    def get(self, job_id: str) -> CrawlResult:
        self.prune()
        job = self._jobs[job_id]
        if job.error:
            raise JobFailed(job.error)
        return job.result

    def report(self, job_id: str) -> CrawlReport:
        result = self.get(job_id)
        scope = self._scopes.get(job_id, CrawlScope(""))
        return CrawlReport(result=result, scope=scope.folder, outside=scope.outside)

    async def wait(self, job_id: str, wait_s: float = 100) -> CrawlResult:
        # Still-running jobs return progress; shield prevents cancellation on timeout.
        with suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(self._tasks[job_id]), wait_s)
        return self.get(job_id)

    async def close(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
