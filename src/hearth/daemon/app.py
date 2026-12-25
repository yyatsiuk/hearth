"""The UDS-only HTTP boundary; all engines and pacing state belong to this service."""

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager, suppress
from datetime import UTC, datetime
from functools import partial
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.routing import Route

from hearth import __version__, registry
from hearth.cache.store import SQLiteCache, reader_hashed
from hearth.config import Settings, paths
from hearth.config.github_auth import GitHubAuthStatus, github_credentials
from hearth.connected_browser.routes import register as register_browser
from hearth.connected_browser.service import ConnectedBrowser
from hearth.crawl.run import SiteReader
from hearth.daemon.batch import BatchTasks, prepare_output
from hearth.daemon.batch_protocol import BATCH_MEDIA, BATCH_ROW
from hearth.daemon.build import build_id
from hearth.daemon.documents import AdmittedEngine
from hearth.daemon.engine_factory import create_engine, page_counts
from hearth.daemon.evidence import register as register_evidence
from hearth.daemon.evidence_answer import register as register_evidence_answer
from hearth.daemon.jobs import JobFailed, Jobs
from hearth.daemon.legacy_notice import LegacyNotices
from hearth.daemon.logging import configure_logging, log_request
from hearth.daemon.login_session import ENDED, HEADER, SessionWatch
from hearth.daemon.replies import register as register_replies
from hearth.daemon.scrape_call import Reads
from hearth.daemon.search_sources import SearchSources
from hearth.daemon.searxng import SearxngStopped, own_searxng
from hearth.daemon.stats import UsageStats, collect_stats
from hearth.daemon.stopping import (
    REFUSAL,
    REFUSED_HEADER,
    STOP_HEADER,
    Presented,
    identity_token,
    presented_by,
    stop_reason,
)
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.models import Document, SearchOptions, SearchResponse
from hearth.policy.gate import PolicyGate
from hearth.reading.journal import ReadJournal, record_search
from hearth.search.client import SearxngClient as SearchClient
from hearth.search.fusion import EngineList
from hearth.search.health import status as search_status
from hearth.search.order_so_far import OrderSoFar
from hearth.search.parsing import EngineChoiceMismatch
from hearth.tools.registration import cli_manager, tool_manager
from hearth.tools.requests import (
    BatchRequest,
    BatchSearchRequest,
    Health,
    ScrapeRequest,
    validation_settings,
)
from hearth.unlock.agent import Unlocks

_READ_SHUTDOWN_S = 5

# Keep usage rows from these tools under the existing stats categories.
_READ_LOG_NAMES = {
    "outline": "scrape",
    "batch_scrape": "batch",
    "save": "scrape",  # A save of several pages logs itself as a batch.
    "library_add": "crawl",
    "cli_library_add": "crawl",
}


def _log_operation(request: Request) -> str:
    path = request.url.path
    if path.startswith("/v1/reply/tools/"):
        name = path.removeprefix("/v1/reply/tools/")
        if name in _READ_LOG_NAMES:
            return _READ_LOG_NAMES[name]
        if entry := registry.tool(name):
            return entry.calls[name].stats or name.replace("_", "-")
        if tool_manager.get_tool(name) or cli_manager.get_tool(name):
            return name.replace("_", "-")
        return "unknown"
    name = path.removeprefix("/v1/").partition("/")[0]
    route = request.scope.get("route")
    # A policy refusal may finish before routing. Match its prefix to a registered path too.
    routes = (route,) if isinstance(route, Route) else request.app.routes
    for registered in routes:
        if isinstance(registered, Route) and registered.path.split("/")[1:3] == ["v1", name]:
            return name
    return "unknown"


class SearxngClient(SearchClient):
    """At the daemon boundary each completed query, including a batch item, has a result count."""

    async def search(
        self,
        query: str,
        options: SearchOptions | None = None,
        *,
        fresh: bool = False,
        single_form: bool = False,
        on_answer: Callable[[tuple[EngineList, ...]], None] | None = None,
        on_order: Callable[[OrderSoFar], None] | None = None,
    ) -> SearchResponse:
        return await record_search(
            super().search(
                query,
                options,
                fresh=fresh,
                on_answer=on_answer,
                on_order=on_order,
                single_form=single_form,
            ),
            search_status,
        )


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
        self.search_sources = SearchSources(self.gate)
        own = own_searxng(paths().home, self.gate)
        client: Callable[..., SearxngClient] = SearxngClient
        self.search = (client if own is None else partial(client, transport=own))(
            settings.search,
            engine=self.engine,
            cache=self.cache,
            augment=self.search_sources,
            gate=self.gate,
        )
        self.jobs = Jobs(self.engine, self.reader, settings, operation=self.engine.operation)
        # The window an agent's `unlock` opened, waiting for the person.
        self.unlocks = Unlocks(self.gate)
        self.batch_tasks: BatchTasks = set()
        self.unwinding_reads: set[asyncio.Task[object]] = set()
        self.last_used = time.monotonic()
        self.active_requests = 0
        self.login_session = SessionWatch()

    async def close(self) -> None:
        async with AsyncExitStack() as resources:
            # Register in reverse dependency order so every closer runs on error or cancellation.
            resources.push_async_callback(self.cache.close)
            resources.push_async_callback(self.engine.close)
            resources.push_async_callback(self.reader.close)
            resources.push_async_callback(self.search_sources.close)
            resources.push_async_callback(self.search.close)
            resources.push_async_callback(self.jobs.close)
            resources.push_async_callback(self.unlocks.close)
            resources.push_async_callback(self.connected.close, transport_lost=True)
            for task in self.batch_tasks:
                task.cancel()
            # Offer reads have already received cancellation. A second cancel could
            # interrupt their cleanup. Both sets share one wait inside lifespan's 30 s.
            tasks = (*self.batch_tasks, *self.unwinding_reads)
            if tasks:
                _, pending = await asyncio.wait(tasks, timeout=_READ_SHUTDOWN_S)
                if pending:
                    logging.getLogger(__name__).warning(
                        "%d reads still closing at daemon shutdown", len(pending)
                    )

    async def usage(self, days: int) -> UsageStats:
        await self.gate.refresh_policy()
        usage = await collect_stats(self.gate.settings, days=days)
        return usage.model_copy(update={"page_core": page_counts()})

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
                and not self.unlocks.running
                and not self.engine.finishing
                and time.monotonic() - self.last_used >= self.settings.daemon.idle_exit_s
            ):
                shutdown()
                return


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
    journal = ReadJournal(paths().log_file.parent / "reads")
    identity = Health(version=__version__, build_id=build_id(), pid=os.getpid())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await asyncio.to_thread(journal.prune, datetime.now(UTC).date())
        retention = asyncio.create_task(journal.daily())
        if service.cache.path.is_file():
            service.cache.schedule_maintenance()
        watcher = asyncio.create_task(service.idle_watch(shutdown))
        hashing = asyncio.create_task(reader_hashed())  # ready before the first page is stored
        warming = asyncio.create_task(asyncio.to_thread(pdf_ocr.start_warm_up))
        try:
            yield
        finally:
            await hashing
            await warming
            retention.cancel()
            with suppress(asyncio.CancelledError):
                await retention
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            try:
                await asyncio.wait_for(service.close(), timeout=30)
            finally:
                await journal.drain()

    app = FastAPI(
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(journal.bind)],
    )

    @app.middleware("http")
    async def request_log(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # Authenticated native polling keeps a connected profile available without Chrome leases.
        native = request.url.path.startswith("/v1/browser/")
        # Health reads nothing. Under the lease it queued behind Chrome launches and context
        # setup on the browser lock, past the client's 1 s limit (2026-11-18 load runs).
        leased = not native and not (
            request.url.path in {"/v1/health", "/v1/github/auth"}
            or request.url.path.startswith("/v1/reply/catalog/")
        )
        started = time.monotonic()
        # An evidence call's deadline counts from here, queue time included (evidence.py).
        request.state.received = asyncio.get_running_loop().time()
        service.active_requests += 1
        request.state.in_flight = service.active_requests
        fields: dict[str, object] = {"status": "error", "in_flight": request.state.in_flight}
        try:
            response: Response | None = None if native else await _policy_mismatch(service, request)
            if response is None:
                response = (
                    await _read_with_browser_lease(service, request, call_next)
                    if leased
                    else await call_next(request)
                )
            if response.status_code >= 400:
                fields["http_status"] = response.status_code
            else:
                fields["status"] = "ok"
            return response
        except BaseException as exc:
            fields["ended"] = (
                "cancelled" if isinstance(exc, asyncio.CancelledError) else type(exc).__name__
            )
            raise
        finally:
            service.active_requests -= 1
            service.last_used = time.monotonic()
            if not native and not getattr(request.state, "batch_stream", False):
                fields.update(getattr(request.state, "log_fields", {}))
                operation = _log_operation(request)
                log_request(logger, operation, int((time.monotonic() - started) * 1000), fields)

    @app.exception_handler(EngineChoiceMismatch)
    async def engine_choice_mismatch(request: Request, exc: Exception) -> Response:
        return JSONResponse(status_code=412, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    @app.exception_handler(OSError)
    async def expected_error(request: Request, exc: Exception) -> Response:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(SearxngStopped)
    async def search_stopped(request: Request, exc: Exception) -> Response:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.get("/v1/health")
    async def health(response: Response) -> Health:
        if await service.login_session.ended():
            response.headers[HEADER] = ENDED
        return await service.health(identity)

    @app.get("/v1/github/auth")
    async def github_auth() -> GitHubAuthStatus:
        auth = github_credentials(service.gate.settings.adapters.github)
        return await auth.status()

    reads = Reads(service, logger)
    register_browser(app, service.connected)
    register_evidence(app, service.engine, service.gate)
    register_evidence_answer(app, service.engine, service.gate, service.search, service.cache.kept)
    notices = LegacyNotices()

    @app.post("/v1/scrape")
    async def scrape(body: ScrapeRequest, request: Request) -> Document:
        doc = await reads.scrape(body, request)
        # Legacy availability only renders warnings on a failed source, so do not
        # consume its session's notice on a successful fresh travel read.
        if body.options.fresh and body.options.fallback is False and body.browser == "public":
            return doc
        return notices.document(doc, request, body.source)

    app.post("/v1/search")(reads.search)
    app.get("/v1/search/engines")(reads.search_engines)

    @app.post("/v1/batch-search")
    async def batch_search(
        body: BatchSearchRequest, request: Request
    ) -> tuple[SearchResponse, ...]:
        results = await reads.batch_search(body, request)
        return tuple(notices.search(result, request, body.source) for result in results)

    app.post("/v1/changes")(reads.changes)
    app.post("/v1/map")(reads.site_map)
    app.post("/v1/map/report")(reads.site_map_report)
    app.post("/v1/crawl")(reads.crawl)
    app.post("/v1/crawl/report")(reads.crawl_report)
    app.get("/v1/jobs/{job_id}")(reads.job_status)
    app.get("/v1/jobs/{job_id}/report")(reads.job_report)
    _register_batch(app, reads, notices)
    register_replies(app, reads)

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
            login_session_ended=await service.login_session.ended(),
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


def _register_batch(app: FastAPI, reads: Reads, notices: LegacyNotices) -> None:
    service = reads.service

    @app.post("/v1/batch", response_model=tuple[Document, ...])
    async def batch(body: BatchRequest, request: Request) -> tuple[Document, ...] | Response:
        if request.headers.get("Accept") != BATCH_MEDIA:
            docs = await reads.batch(body, request)
            return tuple(notices.document(doc, request, body.source) for doc in docs)
        output = await prepare_output(body, service.settings)

        async def stream() -> AsyncIterator[bytes]:
            async with aclosing(reads.batch_stream(body, request, output)) as pages:
                async for index, doc in pages:
                    shown = notices.document(doc, request, body.source)
                    yield BATCH_ROW.dump_json((index, shown)) + b"\n"

        request.state.batch_stream = True
        return StreamingResponse(stream(), media_type=BATCH_MEDIA)
