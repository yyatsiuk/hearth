"""The UDS-only HTTP boundary; all engines and pacing state belong to this service."""

import asyncio
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager, suppress
from logging import Logger
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.base import RequestResponseEndpoint

from hearth import __version__
from hearth.cache import SQLiteCache
from hearth.changes.models import ChangesReport
from hearth.config import Settings, paths
from hearth.connected_browser.after_check import AfterCheck
from hearth.connected_browser.fallback import after_login
from hearth.connected_browser.routes import register as register_browser
from hearth.connected_browser.service import ConnectedBrowser
from hearth.crawl import SiteReader, map_site
from hearth.daemon.batch import BatchTasks, batch_pages, batch_scrape, prepare_output
from hearth.daemon.batch_protocol import BATCH_MEDIA, BATCH_ROW
from hearth.daemon.build import build_id
from hearth.daemon.documents import AdmittedEngine
from hearth.daemon.engine_factory import create_engine
from hearth.daemon.evidence import register as register_evidence
from hearth.daemon.evidence_answer import register as register_evidence_answer
from hearth.daemon.jobs import JobFailed, Jobs
from hearth.daemon.logging import configure_logging, log_request
from hearth.daemon.schemas import (
    BatchRequest,
    BatchSearchRequest,
    ChangesRequest,
    CrawlRequest,
    Health,
    MapRequest,
    ScrapeRequest,
    SearchRequest,
    validation_settings,
)
from hearth.daemon.stopping import (
    REFUSAL,
    REFUSED_HEADER,
    STOP_HEADER,
    Presented,
    identity_token,
    presented_by,
    stop_reason,
)
from hearth.engine.signed_in import signed_in_scope
from hearth.models import CrawlReport, CrawlResult, Document, MapReport, SearchResponse
from hearth.output import allowed_roots, preflight_output, save_section
from hearth.policy import PolicyGate
from hearth.search import SearxngClient
from hearth.search.budget import bound_batch_response
from hearth.site_map import map_report
from hearth.stats import UsageStats, collect_stats


class Service:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.cache = SQLiteCache(settings=settings.cache)
        self.gate = PolicyGate(settings)
        self.connected = ConnectedBrowser(self.gate)
        self.engine = AdmittedEngine(
            create_engine(settings, cache=self.cache, gate=self.gate), self.gate
        )
        self.reader = SiteReader(gate=self.gate)
        self.search = SearxngClient(settings.search, engine=self.engine, cache=self.cache)
        self.jobs = Jobs(self.engine, self.reader, settings, operation=self.engine.operation)
        self.batch_tasks: BatchTasks = set()
        self.last_used = time.monotonic()
        self.active_requests = 0

    async def close(self) -> None:
        await self.connected.close(transport_lost=True)
        await self.jobs.close()
        if self.batch_tasks:
            await asyncio.wait(self.batch_tasks)
        await self.search.close()
        await self.reader.close()
        await self.engine.close()

    async def usage(self, days: int) -> UsageStats:
        await self.gate.refresh_policy()
        return await collect_stats(self.gate.settings, days=days)

    async def health(self, identity: Health) -> Health:
        await self.gate.refresh_policy()
        loaded = self.gate.settings
        return identity.model_copy(
            update={
                "policy_identity": loaded.policy_identity,
                "policy_hash": loaded.policy_hash,
                "policy_rules": (len(loaded.machine_policy.rules), len(loaded.policy)),
                "policy_error": self.gate.policy_error,
            }
        )

    async def idle_watch(self, shutdown: Callable[[], None]) -> None:
        while True:
            await asyncio.sleep(1)
            self.jobs.prune()
            if (
                not self.active_requests
                and not self.jobs.running
                and time.monotonic() - self.last_used >= self.settings.daemon.idle_exit_s
            ):
                shutdown()
                return


def _document_fields(doc: Document) -> dict[str, object]:
    return {
        "host": urlsplit(doc.url).hostname or "",
        "tier": doc.tier,
        "status": doc.status,
        "block_kind": doc.block.kind if doc.block else None,
        "words": doc.stats.words,
        "cached": doc.cached,
        "connected_ip_version": doc.diagnostics.connected_ip_version,
    }


async def _policy_mismatch(service: Service, request: Request) -> JSONResponse | None:
    if request.url.path in {"/v1/health", "/v1/shutdown"}:
        return None
    expected = request.headers.get("X-Hearth-Policy")
    await service.gate.refresh_policy()
    if expected is not None and (
        service.gate.policy_error or expected != service.gate.settings.policy_hash
    ):
        return JSONResponse(
            status_code=409,
            content={"detail": "Policy identity changed; reconnect before retrying"},
            headers={"X-Hearth-Policy-Mismatch": "1"},
        )
    return None


async def _read_with_browser_lease(
    service: Service, request: Request, call_next: RequestResponseEndpoint
) -> Response:
    async with service.engine.operation():
        with validation_settings(service.gate.settings):
            return await call_next(request)


def create_app(  # noqa: PLR0915 - one registration boundary for the daemon routes
    settings: Settings, shutdown: Callable[[], None]
) -> FastAPI:
    service = Service(settings)
    logger = configure_logging(paths().log_file, settings.daemon)
    identity = Health(version=__version__, build_id=build_id(), pid=os.getpid())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        watcher = asyncio.create_task(service.idle_watch(shutdown))
        try:
            yield
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            await asyncio.wait_for(service.close(), timeout=30)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def request_log(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # Authenticated native polling keeps a connected profile available without Chrome leases.
        native = request.url.path.startswith("/v1/browser/")
        # Health reads nothing. Under the lease it queued behind Chrome launches and context
        # setup on the browser lock, past the client's 1 s limit (2026-11-18 load runs).
        leased = not native and request.url.path != "/v1/health"
        started = time.monotonic()
        # An evidence call's deadline counts from here, queue time included (evidence.py).
        request.state.received = asyncio.get_running_loop().time()
        service.active_requests += 1
        status = "error"
        try:
            if not native and (refused := await _policy_mismatch(service, request)):
                return refused
            response = (
                await _read_with_browser_lease(service, request, call_next)
                if leased
                else await call_next(request)
            )
            status = "ok" if response.status_code < 400 else "error"
            return response
        finally:
            service.active_requests -= 1
            service.last_used = time.monotonic()
            operation = (
                request.url.path.split("/")[2] if request.url.path.startswith("/v1/") else "unknown"
            )
            fields = {"status": status, **getattr(request.state, "log_fields", {})}
            if not native and not getattr(request.state, "batch_stream", False):
                log_request(logger, operation, int((time.monotonic() - started) * 1000), fields)

    @app.exception_handler(ValueError)
    @app.exception_handler(OSError)
    async def expected_error(request: Request, exc: Exception) -> Response:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.get("/v1/health")
    async def health() -> Health:
        return await service.health(identity)

    _register_reads(app, service)
    _register_batch(app, service, logger)

    @app.post("/v1/crawl")
    async def crawl(body: CrawlRequest, request: Request) -> CrawlResult:
        fields: dict[str, object] = {"host": urlsplit(body.url).hostname or "", "tier": "crawl"}
        request.state.log_fields = fields
        result = await service.jobs.wait(service.jobs.start(body))
        outcome = (
            "ok" if not result.failure and all(p.status == "ok" for p in result.pages) else "error"
        )
        request.state.log_fields = {
            **fields,
            "status": outcome if result.done else "running",
            "words": sum(page.words for page in result.pages),
        }
        return result

    @app.post("/v1/crawl/report")
    async def crawl_report(body: CrawlRequest, request: Request) -> CrawlReport:
        """`/v1/crawl` with the folder the crawl kept to; a new endpoint for new clients."""
        result = await crawl(body, request)
        return service.jobs.report(result.job_id)

    @app.get("/v1/jobs/{job_id}")
    async def job_status(job_id: str) -> CrawlResult:
        try:
            return service.jobs.get(job_id)
        except KeyError as exc:
            raise HTTPException(404, "Unknown or expired crawl job") from exc
        except JobFailed as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/v1/jobs/{job_id}/report")
    async def job_report(job_id: str) -> CrawlReport:
        try:
            return service.jobs.report(job_id)
        except KeyError as exc:
            raise HTTPException(404, "Unknown or expired crawl job") from exc
        except JobFailed as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.exception_handler(JobFailed)
    async def failed_job(request: Request, exc: JobFailed) -> Response:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.get("/v1/stats")
    async def stats(days: Annotated[int, Query(ge=1)] = 7) -> UsageStats:
        return await service.usage(days)

    @app.post("/v1/shutdown")
    async def stop(request: Request) -> Response:
        await service.gate.refresh_policy()
        loaded = service.gate.settings
        reason = stop_reason(
            intent=request.headers.get(STOP_HEADER),
            requester=presented_by(request.headers),
            daemon=Presented(
                identity.build_id, loaded.policy_hash, identity_token(loaded.policy_identity)
            ),
            installed_build=await asyncio.to_thread(build_id),
            policy_error=service.gate.policy_error,
        )
        if reason is None:
            # A client with older code than this daemon: it would start a daemon it
            # cannot use either, and take this one from every other session.
            logger.warning({"operation": "diagnostic", "event": "stop_refused"})
            return JSONResponse(
                status_code=409, content={"detail": REFUSAL}, headers={REFUSED_HEADER: "1"}
            )
        await service.connected.close(transport_lost=True)
        shutdown()
        return JSONResponse({"stopping": True})

    return app


def _register_reads(app: FastAPI, service: Service) -> None:
    settings = service.settings
    register_browser(app, service.connected)
    register_evidence(app, service.engine, service.gate)
    register_evidence_answer(app, service.engine, service.gate, service.search)

    @app.post("/v1/scrape")
    async def scrape(body: ScrapeRequest, request: Request) -> Document:
        if (
            body.browser == "connected"
            and body.source == "mcp"
            and not service.gate.settings.connected_mcp
        ):
            raise ValueError(
                "Connected MCP reads are disabled; enable connected_browser.allow_mcp in config"
            )
        roots = allowed_roots(body.cwd, settings)
        target = (
            preflight_output(Path(body.cwd) / body.save_to, roots, overwrite=body.overwrite)
            if body.save_to
            else None
        )
        started = asyncio.get_running_loop().time()
        # Only a single auto scrape can use the connected profile. The callback applies
        # the configured access mode before the public reader tries recovery.
        automatic = body.browser == "auto" and (
            body.source == "cli" or service.gate.settings.connected_mcp
        )
        with signed_in_scope(AfterCheck(service.connected, body.url) if automatic else None):
            document = await (
                service.connected.scrape(body.url, body.options)
                if body.browser == "connected"
                else service.engine.scrape(body.url, body.options)
            )
        if automatic and not service.gate.settings.connected_any_site.enabled:
            document = await after_login(
                service.connected, body.url, body.options, document, started
            )
        if target and document.ok:
            # The whole document goes back so the client can name the section and its size;
            # an unknown section writes nothing and the client reports the mismatch.
            saved = await asyncio.to_thread(
                save_section, document, body.section, target, roots, overwrite=body.overwrite
            )
            document = document.model_copy(update={"saved_path": saved})
        request.state.log_fields = _document_fields(document)
        return document

    @app.post("/v1/search")
    async def search(body: SearchRequest, request: Request) -> SearchResponse:
        response = await service.search.search(body.query, body.options, fresh=body.fresh)
        request.state.log_fields = {
            "status": "empty"
            if not response.results
            else ("degraded" if response.degraded else "ok"),
            "tier": "search",
            "cached": response.cached,
            "empty_search": not response.results,
        }
        return response

    @app.get("/v1/search/engines")
    async def search_engines() -> tuple[str, ...]:
        return await service.search.enabled_engines(fresh=True)

    @app.post("/v1/batch-search")
    async def batch_search(
        body: BatchSearchRequest, request: Request
    ) -> tuple[SearchResponse, ...]:
        responses = await service.search.batch_search(body.queries, body.options)
        request.state.log_fields = {
            "status": "ok" if all(r.results and not r.degraded for r in responses) else "degraded",
            "tier": "search",
            "cached": all(r.cached for r in responses),
            "empty_search": any(not r.results for r in responses),
        }
        return tuple(bound_batch_response(response) for response in responses)

    @app.post("/v1/changes")
    async def changes(body: ChangesRequest, request: Request) -> ChangesReport:
        report = await service.engine.changes(body.target, body.since)
        request.state.log_fields = {
            "host": (urlsplit(report.sources[0]).hostname or "") if report.sources else "",
            "tier": "changes",
            "status": "error" if report.error else "ok",
            "cached": report.cached,
        }
        return report

    @app.post("/v1/map")
    async def site_map(body: MapRequest, request: Request) -> tuple[str, ...]:
        request.state.log_fields = {"host": urlsplit(body.url).hostname or "", "tier": "map"}
        return await map_site(
            service.engine, body.url, body.search, body.limit, reader=service.reader
        )

    @app.post("/v1/map/report")
    async def site_map_report(body: MapRequest, request: Request) -> MapReport:
        request.state.log_fields = {"host": urlsplit(body.url).hostname or "", "tier": "map"}
        return await map_report(
            service.engine, body.url, body.search, body.limit, reader=service.reader
        )


def _batch_fields(result: list[Document] | tuple[Document, ...]) -> dict[str, object]:
    return {
        "status": "ok" if result and all(d.ok for d in result) else "error",
        "words": sum(d.stats.words for d in result),
        "cached": bool(result) and all(d.cached for d in result),
        "tier": "batch",
        "pages": len(result),
        "pages_read": sum(d.ok for d in result),
    }


def _register_batch(app: FastAPI, service: Service, logger: Logger) -> None:
    @app.post("/v1/batch", response_model=tuple[Document, ...])
    async def batch(body: BatchRequest, request: Request) -> tuple[Document, ...] | Response:
        received: float = request.state.received
        if request.headers.get("Accept") != BATCH_MEDIA:
            result = await batch_scrape(
                service.engine,
                body,
                service.settings,
                received=received,
                running=service.batch_tasks,
            )
            request.state.log_fields = _batch_fields(result)
            return result
        output = await prepare_output(body, service.settings)

        async def stream() -> AsyncIterator[bytes]:
            result: list[Document] = []
            service.active_requests += 1
            try:
                async with (
                    service.engine.operation(),
                    aclosing(
                        batch_pages(service.engine, body, output, received, service.batch_tasks)
                    ) as pages,
                ):
                    async for item in pages:
                        result.append(item[1])
                        yield BATCH_ROW.dump_json(item) + b"\n"
            finally:
                service.active_requests -= 1
                service.last_used = time.monotonic()
                fields = _batch_fields(result)
                if len(result) != len(body.urls):
                    fields["status"] = "cancelled"
                elapsed = int((asyncio.get_running_loop().time() - received) * 1000)
                log_request(logger, "batch", elapsed, fields)

        request.state.batch_stream = True
        return StreamingResponse(stream(), media_type=BATCH_MEDIA)
