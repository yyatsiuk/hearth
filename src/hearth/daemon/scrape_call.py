"""Read operations shared by the raw-data and rendered daemon endpoints."""

import asyncio
import time
from collections import Counter
from collections.abc import AsyncGenerator
from contextlib import aclosing, suppress
from logging import Logger
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from hearth.changes.models import ChangesReport
from hearth.changes.runtime_reading import RuntimeReport
from hearth.changes.runtime_reading import read as read_runtime
from hearth.changes.runtime_releases import SPECS
from hearth.connected_browser.after_check import AutomaticRead
from hearth.connected_browser.fallback import after_login
from hearth.connected_browser.offer import ChromeOffer
from hearth.connected_browser.service import ConnectedBrowser
from hearth.crawl.run import map_site
from hearth.crawl.site_map import map_report
from hearth.daemon import early_reads, single_read
from hearth.daemon.batch import BatchOutput, batch_pages, batch_scrape
from hearth.daemon.jobs import JobFailed
from hearth.daemon.logging import log_request
from hearth.daemon.tool_support import current
from hearth.engine.ladder.recent_checks import recent_checks
from hearth.engine.ladder.signed_in import signed_in_scope
from hearth.engine.table.read import export_files
from hearth.models import (
    CrawlReport,
    CrawlResult,
    Document,
    MapReport,
    SearchResponse,
)
from hearth.output.files import copy_confined, save_section
from hearth.output.paths import allowed_roots, preflight_output
from hearth.reading.journal import page_read
from hearth.reading.steps import decoded, finish_read, read_steps, step, timed
from hearth.search.budget import bound_batch_response
from hearth.search.health import status as search_status
from hearth.text.urls import log_url_host
from hearth.tools.requests import (
    BatchRequest,
    BatchSearchRequest,
    ChangesRequest,
    CrawlRequest,
    MapRequest,
    ScrapeRequest,
    SearchRequest,
)

if TYPE_CHECKING:
    from hearth.daemon.app import Service


async def _copy_export(target: Path, source: Path, roots: tuple[Path, ...], overwrite: bool) -> str:
    copying = asyncio.create_task(
        asyncio.to_thread(copy_confined, target, source, roots, overwrite=overwrite)
    )
    try:
        return await asyncio.shield(copying)
    except asyncio.CancelledError as cancelled:
        # Cancelling an await cannot stop this thread. Keep its source until the copy finishes.
        while not copying.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({copying})
        raise cancelled from copying.exception()


class Reads:
    def __init__(self, service: "Service", logger: Logger) -> None:
        self.service = service
        self.logger = logger
        self._offer: ChromeOffer | None = None

    @property
    def offer(self) -> ChromeOffer:
        if self._offer is None:
            self._offer = ChromeOffer(self.service.connected)
        return self._offer

    async def scrape(self, body: ScrapeRequest, request: Request) -> Document:
        async def read() -> Document:
            with export_files():
                return await self._scrape(body)

        with read_steps() as steps, page_read(body.url) as page:
            document = page.returned(
                await single_read.bounded(
                    request,
                    body.url,
                    body.options.timeout_s,
                    read,
                    lambda doc: doc,
                    self.service.unwinding_reads,
                    connected=body.browser == "connected",
                )
            )
        elapsed_ms = int((asyncio.get_running_loop().time() - request.state.received) * 1000)
        document = finish_read(document, elapsed_ms, steps)
        if body.browser == "auto" and not (body.options.screenshots or body.options.wait_for):
            document = await self.offer.noted(document, body.url, body.source)
        request.state.log_fields = _document_fields(document)
        return document

    async def _scrape(self, body: ScrapeRequest) -> Document:
        if (
            body.browser == "connected"
            and body.source == "mcp"
            and not self.service.gate.settings.connected_mcp
        ):
            raise ValueError(
                "Connected MCP reads are disabled; enable connected_browser.allow_mcp in config"
            )
        roots = allowed_roots(body.cwd, self.service.settings)
        target = (
            preflight_output(Path(body.cwd) / body.save_to, roots, overwrite=body.overwrite)
            if body.save_to
            else None
        )
        started = asyncio.get_running_loop().time()
        # A single auto scrape checks the configured access mode before public recovery.
        automatic = body.browser == "auto" and (
            body.source == "cli" or self.service.gate.settings.connected_mcp
        )
        with signed_in_scope(
            AutomaticRead(self.service.connected, body.url) if automatic else None
        ):
            document = await (
                timed("owner", self.service.connected.scrape(body.url, body.options))
                if body.browser == "connected"
                else early_reads.read(self.service.engine, body)
                if self.service.gate.settings.early_answers.enabled
                else self.service.engine.scrape(body.url, body.options)
            )
        if automatic and not self.service.gate.settings.connected_any_site.enabled:
            document = await timed(
                "owner",
                after_login(self.service.connected, body.url, body.options, document, started),
            )
        if body.browser == "connected" or document.tier == "connected_browser":
            recent_checks(self.service.gate).clear_on_success(document)
        if target and document.ok:
            with step("save"):
                if rows := document.meta.get("table_export"):
                    # A data file's rows were written by its scan; copy them as they are.
                    saved: str | None
                    saved = await _copy_export(target, Path(rows), roots, body.overwrite)
                else:
                    # Preserve the source document for section breadcrumbs and saved-size reporting.
                    saved = await asyncio.to_thread(
                        save_section,
                        document,
                        body.section,
                        target,
                        roots,
                        overwrite=body.overwrite,
                    )
            document = document.model_copy(update={"saved_path": saved})
        return document

    async def search(self, body: SearchRequest, request: Request) -> SearchResponse:
        response = await self.service.search.search(body.query, body.options, fresh=body.fresh)
        status = search_status(response)
        request.state.log_fields = {
            "status": status,
            "tier": "search",
            "cached": response.cached,
            "empty_search": status == "empty",
        }
        return response

    async def search_engines(self) -> tuple[str, ...]:
        return await self.service.search.enabled_engines(fresh=True)

    async def batch_search(
        self, body: BatchSearchRequest, request: Request, *, engine_ranks: bool = False
    ) -> tuple[SearchResponse, ...]:
        reports = await self.service.search.batch_search(body.queries, body.options)
        responses = tuple(
            bound_batch_response(report, engine_ranks=engine_ranks) for report in reports
        )
        statuses = {search_status(r) for r in responses}
        request.state.log_fields = {
            "status": next(iter(statuses)) if len(statuses) == 1 else "degraded",
            "tier": "search",
            "cached": all(r.cached for r in responses),
            "empty_search": "empty" in statuses,
        }
        return responses

    async def changes(self, body: ChangesRequest, request: Request) -> ChangesReport:
        report = await self.service.engine.changes(body.target, body.since, body.changelogs)
        request.state.log_fields = {
            "host": (urlsplit(report.sources[0]).hostname or "") if report.sources else "",
            "tier": "changes",
            "status": "error" if report.error else "ok",
            "cached": report.cached,
        }
        return report

    async def runtime(self, key: str, request: Request) -> RuntimeReport:
        """`changes go`: the project's own release data (runtime_reading.py)."""
        report = await read_runtime(self.service.engine, key)
        request.state.log_fields = {
            "host": urlsplit(SPECS[key].data).hostname or "",
            "tier": "changes",
            "status": "error" if report.error else "ok",
        }
        return report

    async def site_map(self, body: MapRequest, request: Request) -> tuple[str, ...]:
        request.state.log_fields = {"host": log_url_host(body.url), "tier": "map"}
        return await map_site(
            self.service.engine, body.url, body.search, body.limit, reader=self.service.reader
        )

    async def site_map_report(self, body: MapRequest, request: Request) -> MapReport:
        request.state.log_fields = {"host": log_url_host(body.url), "tier": "map"}
        return await map_report(
            self.service.engine, body.url, body.search, body.limit, reader=self.service.reader
        )

    async def crawl(self, body: CrawlRequest, request: Request) -> CrawlResult:
        fields: dict[str, object] = {"host": log_url_host(body.url), "tier": "crawl"}
        request.state.log_fields = fields
        result = await self.service.jobs.wait(self.service.jobs.start(body))
        outcome = (
            "ok" if not result.failure and all(p.status == "ok" for p in result.pages) else "error"
        )
        request.state.log_fields = {
            **fields,
            "status": outcome if result.done else "running",
            "words": sum(page.words for page in result.pages),
        }
        return result

    async def crawl_report(self, body: CrawlRequest, request: Request) -> CrawlReport:
        """`/v1/crawl` with the folder the crawl kept to; a new endpoint for new clients."""
        result = await self.crawl(body, request)
        return self.service.jobs.report(result.job_id)

    async def job_status(self, job_id: str) -> CrawlResult:
        try:
            return self.service.jobs.get(job_id)
        except KeyError as exc:
            raise HTTPException(404, "Unknown or expired crawl job") from exc
        except JobFailed as exc:
            raise HTTPException(409, str(exc)) from exc

    async def job_report(self, job_id: str) -> CrawlReport:
        try:
            return self.service.jobs.report(job_id)
        except KeyError as exc:
            raise HTTPException(404, "Unknown or expired crawl job") from exc
        except JobFailed as exc:
            raise HTTPException(409, str(exc)) from exc

    async def batch(self, body: BatchRequest, request: Request) -> tuple[Document, ...]:
        result = await batch_scrape(
            self.service.engine,
            body,
            self.service.settings,
            received=request.state.received,
            running=self.service.batch_tasks,
            browser=self._batch_browser(body),
        )
        request.state.log_fields = batch_fields(result)
        if self._public_only():
            return result
        return await self.offer.first_noted(result, body.urls, body.source)

    def _public_only(self) -> bool:
        return bool((call := current.get(None)) and call.body.public_only)

    def _batch_browser(self, body: BatchRequest) -> ConnectedBrowser | None:
        if self._public_only():
            return None
        settings = self.service.gate.settings
        if settings.connected_any_site.enabled and (body.source == "cli" or settings.connected_mcp):
            return self.service.connected
        return None

    async def batch_stream(
        self, body: BatchRequest, request: Request, output: BatchOutput | None
    ) -> AsyncGenerator[tuple[int, Document]]:
        service = self.service
        received: float = request.state.received
        result: list[Document] = []
        service.active_requests += 1
        try:
            async with (
                service.engine.operation(),
                aclosing(
                    batch_pages(
                        service.engine,
                        body,
                        output,
                        received,
                        service.batch_tasks,
                        self._batch_browser(body),
                    )
                ) as pages,
            ):
                # One reply names the person's Chrome at most once, whatever number was refused.
                offered = self._public_only()
                async for index, document in pages:
                    shown = document
                    if not offered:
                        shown = await self.offer.noted(document, body.urls[index], body.source)
                        offered = shown is not document
                    result.append(shown)
                    yield index, shown
        finally:
            service.active_requests -= 1
            service.last_used = time.monotonic()
            fields = batch_fields(result)
            fields["in_flight"] = request.state.in_flight
            if len(result) != len(body.urls):
                fields["status"] = "cancelled"
            elapsed = int((asyncio.get_running_loop().time() - received) * 1000)
            log_request(self.logger, "batch", elapsed, fields)


def _document_fields(doc: Document) -> dict[str, object]:
    fields: dict[str, object] = {
        "host": log_url_host(doc.url),
        "tier": doc.tier,
        "status": doc.status,
        "block_kind": doc.block.kind if doc.block else None,
        "words": doc.stats.words,
        "cached": doc.cached,
        "read_ms": doc.diagnostics.total_ms,
        "connected_ip_version": doc.diagnostics.connected_ip_version,
    }
    # Which step took the time, by step name in seconds (read_steps.py); a new key only.
    if steps := decoded(doc.meta):
        fields["steps"] = steps
    return fields


def batch_fields(result: list[Document] | tuple[Document, ...]) -> dict[str, object]:
    unread = Counter(d.block.kind if d.block else d.status for d in result if not d.ok)
    fields: dict[str, object] = {
        "status": "ok" if result and all(d.ok for d in result) else "error",
        "words": sum(d.stats.words for d in result),
        "cached": bool(result) and all(d.cached for d in result),
        "tier": "batch",
        "pages": len(result),
        "pages_read": sum(d.ok for d in result),
        "connected_reads": sum(d.tier == "connected_browser" for d in result),
        "page_steps": [decoded(d.meta) for d in result],
    }
    if unread:
        fields["page_kinds"] = dict(sorted(unread.items(), key=lambda item: (-item[1], item[0])))
    return fields
