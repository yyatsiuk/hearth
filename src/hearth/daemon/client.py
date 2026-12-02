"""Thin HTTP-over-UDS clients; no engine, browser or server imports."""

import asyncio
from datetime import UTC, datetime
from types import TracebackType
from typing import Self

import httpx
from pydantic import TypeAdapter, ValidationError

from hearth import registry
from hearth.caller import replying
from hearth.changes.models import ChangesReport
from hearth.daemon.batch_protocol import (
    BATCH_MEDIA,
    BATCH_REPLY_MEDIA,
    BATCH_REPLY_TIMEOUT_S,
    BATCH_ROW,
    batch_lines,
)
from hearth.daemon.batch_recovery import read_rendered_batch
from hearth.daemon.http import MAX_SERVICE_BYTES, BoundedTransport
from hearth.daemon.lifecycle import DaemonUnavailable, ensure_running, presented_policy_hash
from hearth.daemon.paths import paths
from hearth.daemon.reply_protocol import Reply, ReplyCall, ToolCatalog
from hearth.daemon.schemas import (
    ENOUGH_HEADER,
    SPARES_HEADER,
    BatchRequest,
    BatchSearchRequest,
    ChangesRequest,
    CrawlRequest,
    EvidenceAnswer,
    EvidenceRead,
    EvidenceReadRequest,
    EvidenceRequest,
    MapRequest,
    ScrapeRequest,
    SearchRequest,
)
from hearth.models import CrawlReport, CrawlResult, Document, Frozen, MapReport, SearchResponse
from hearth.policy_files import PolicyError
from hearth.tool_sets import ToolSet

_DOCUMENTS = TypeAdapter(tuple[Document, ...])
CATALOG_WAIT_S = 0.15


class ServiceError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        # The daemon's HTTP status; 404 from a daemon that has no such endpoint.
        self.status = status


class ServiceClient:
    def __init__(self) -> None:
        self._http = httpx.AsyncClient(
            transport=BoundedTransport(
                httpx.AsyncHTTPTransport(uds=str(paths().socket)), MAX_SERVICE_BYTES
            ),
            base_url="http://hearth",
            timeout=BATCH_REPLY_TIMEOUT_S,
        )

    async def __aenter__(self) -> Self:
        try:
            await ensure_running()
        except BaseException:
            await self._http.aclose()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._http.aclose()

    async def request(
        self,
        method: str,
        endpoint: str,
        body: Frozen | None = None,
        headers: dict[str, str] | None = None,
    ) -> object:
        if method == "POST" and endpoint == "/v1/batch" and isinstance(body, BatchRequest):
            return await self.batch(body)
        try:
            response = await self._request_with_retry(
                method,
                endpoint,
                body,
                headers or {},
                installed_reply=endpoint.startswith("/v1/reply/"),
            )
            if response.is_error:
                raise ServiceError(
                    f"Daemon request failed ({response.status_code}): {response.text[:1000]}",
                    response.status_code,
                )
            data: object = response.json()
            return data
        except PolicyError:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise DaemonUnavailable(f"Daemon connection failed: {type(exc).__name__}") from exc
        except httpx.TimeoutException as exc:
            raise ServiceError(
                "The daemon reply did not finish before the client deadline."
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ServiceError(f"Daemon reply failed ({type(exc).__name__}).") from exc

    async def _request_with_retry(
        self,
        method: str,
        endpoint: str,
        body: Frozen | None,
        headers: dict[str, str],
        *,
        stream: bool = False,
        installed_reply: bool = False,
    ) -> httpx.Response:
        payload = body.model_dump(mode="json") if body else None
        # Sync and refresh can contain several independently bounded mirror jobs.
        timeout = (
            httpx.Timeout(BATCH_REPLY_TIMEOUT_S, read=None)
            if endpoint.endswith(("/library_sync", "/cli_library_sync", "/cli_library_refresh"))
            else httpx.USE_CLIENT_DEFAULT
        )
        # A registered tool's paced series of reads (registry.CallFacts.long_read).
        if (
            isinstance(body, ReplyCall)
            and (long_read := registry.facts(endpoint.rsplit("/", 1)[-1]).long_read)
            and long_read(body.arguments)
        ):
            timeout = httpx.Timeout(BATCH_REPLY_TIMEOUT_S, read=370)
        for attempt in range(2):
            # Long-lived clients can reconnect to a daemon replaced by another policy's client.
            health = await ensure_running()
            expected = health.policy_hash if installed_reply else await presented_policy_hash()
            try:
                request = self._http.build_request(
                    method,
                    endpoint,
                    json=payload,
                    timeout=timeout,
                    headers={**headers, "X-Hearth-Policy": expected},
                )
                response = await self._http.send(request, stream=stream)
                if response.headers.get("X-Hearth-Policy-Mismatch") == "1" and not attempt:
                    await response.aclose()
                    continue  # Explicit refusal happened before any side effect; safe to retry.
                return response
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # Only connection establishment is definitely before server execution.
                # Replaying a lost POST response could duplicate a running crawl.
                if attempt:
                    raise
        raise AssertionError("Retry loop exhausted")

    async def reply(self, name: str, call: ReplyCall) -> Reply:
        if name in {"", ".", ".."} or not all(
            char.isascii() and (char.isalnum() or char in "_-.") for char in name
        ):
            raise ServiceError("Invalid tool name")
        endpoint = f"/v1/reply/tools/{name}"
        if name == "batch_scrape":
            return await self._rendered_batch(endpoint, call)
        return Reply.model_validate(await self.request("POST", endpoint, call))

    async def _rendered_batch(self, endpoint: str, call: ReplyCall) -> Reply:
        try:
            response = await self._request_with_retry(
                "POST",
                endpoint,
                call,
                {"Accept": BATCH_REPLY_MEDIA},
                stream=True,
                installed_reply=True,
            )
            try:
                if response.is_error:
                    await response.aread()
                    raise ServiceError(
                        f"Daemon request failed ({response.status_code}): {response.text[:1000]}",
                        response.status_code,
                    )
                if response.headers.get("Content-Type", "").partition(";")[0] == BATCH_REPLY_MEDIA:
                    with replying(call.source, "batch_scrape", call.tool_set):
                        return await read_rendered_batch(response)
                # A daemon from before this stream can still answer in one JSON frame.
                return Reply.model_validate_json(await response.aread())
            finally:
                await response.aclose()
        except PolicyError:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise DaemonUnavailable("Could not connect to the local daemon.") from exc
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
            raise ServiceError(f"Daemon batch reply failed ({type(exc).__name__}).") from exc

    async def tool_catalog(self, tool_set: ToolSet) -> ToolCatalog:
        # Discovery is read-only. Only a tool call can start or replace the daemon.
        try:
            async with asyncio.timeout(CATALOG_WAIT_S):
                response = await self._http.get(f"/v1/reply/catalog/{tool_set}")
                response.raise_for_status()
                return ToolCatalog.model_validate_json(response.content)
        except httpx.HTTPError as exc:
            raise ServiceError(f"Daemon catalog unavailable ({type(exc).__name__}).") from exc

    async def scrape(self, request: ScrapeRequest) -> Document:
        return Document.model_validate(await self.request("POST", "/v1/scrape", request))

    async def batch(self, request: BatchRequest) -> tuple[Document, ...]:
        received: dict[int, Document] = {}
        try:
            async with asyncio.timeout(BATCH_REPLY_TIMEOUT_S):
                return await self._batch_reply(request, received)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise DaemonUnavailable("Could not connect to the local daemon.") from exc
        except (TimeoutError, httpx.TimeoutException):
            reason = f"The batch reply did not finish in {BATCH_REPLY_TIMEOUT_S:g} s."
        except httpx.HTTPError as exc:
            reason = f"The batch reply ended early ({type(exc).__name__})."
        count = sum(doc.ok for doc in received.values())
        message = f"{reason} Received {count} of {len(request.urls)} page readings."
        return tuple(
            received[i]
            if i in received
            else Document(
                url=url, final_url=url, status="error", error=message, fetched_at=datetime.now(UTC)
            )
            for i, url in enumerate(request.urls)
        )

    async def _batch_reply(
        self, request: BatchRequest, received: dict[int, Document]
    ) -> tuple[Document, ...]:
        response = await self._request_with_retry(
            "POST", "/v1/batch", request, {"Accept": BATCH_MEDIA}, stream=True
        )
        try:
            if response.is_error:
                await response.aread()
                raise ServiceError(
                    f"Daemon request failed ({response.status_code}): {response.text[:1000]}",
                    response.status_code,
                )
            if response.headers.get("Content-Type", "").partition(";")[0] != BATCH_MEDIA:
                # Older daemons answer with the original ordered JSON array.
                return _DOCUMENTS.validate_json(await response.aread())
            async for line in batch_lines(response):
                index, document = BATCH_ROW.validate_json(line)
                if index in received or not 0 <= index < len(request.urls):
                    raise ServiceError("Invalid batch page index in the daemon reply.")
                received[index] = document
            if len(received) < len(request.urls):
                raise httpx.RemoteProtocolError("Incomplete batch reply")
            return tuple(received[i] for i in range(len(request.urls)))
        finally:
            await response.aclose()

    async def evidence_read(
        self, request: EvidenceReadRequest, *, enough: bool = False
    ) -> EvidenceRead:
        # This client quotes every reading it receives, past the first `pages` too, and with
        # `enough` takes the reply once the call holds the readings the daemon deems enough.
        headers = {SPARES_HEADER: "1", **({ENOUGH_HEADER: "1"} if enough else {})}
        reply = await self.request("POST", "/v1/evidence-read", request, headers=headers)
        return EvidenceRead.model_validate(reply)

    async def evidence(self, request: EvidenceRequest) -> EvidenceAnswer:
        """Search and read in one call; a daemon from before it answers 404 (ServiceError)."""
        answer = EvidenceAnswer.model_validate(await self.request("POST", "/v1/evidence", request))
        return answer.model_copy(
            update={"search": answer.search.for_limit(request.options.max_results)}
        )

    async def search(self, request: SearchRequest) -> SearchResponse:
        response = SearchResponse.model_validate(await self.request("POST", "/v1/search", request))
        return response.for_limit(request.options.max_results)

    async def search_engines(self) -> tuple[str, ...]:
        return TypeAdapter(tuple[str, ...]).validate_python(
            await self.request("GET", "/v1/search/engines")
        )

    async def batch_search(self, request: BatchSearchRequest) -> tuple[SearchResponse, ...]:
        responses = TypeAdapter(tuple[SearchResponse, ...]).validate_python(
            await self.request("POST", "/v1/batch-search", request)
        )
        return tuple(r.for_limit(request.options.max_results) for r in responses)

    async def map(self, request: MapRequest) -> tuple[str, ...]:
        return TypeAdapter(tuple[str, ...]).validate_python(
            await self.request("POST", "/v1/map", request)
        )

    async def map_report(self, request: MapRequest) -> MapReport:
        return MapReport.model_validate(await self.request("POST", "/v1/map/report", request))

    async def changes(self, request: ChangesRequest) -> ChangesReport:
        return ChangesReport.model_validate(await self.request("POST", "/v1/changes", request))

    async def crawl(self, request: CrawlRequest) -> CrawlResult:
        return CrawlResult.model_validate(await self.request("POST", "/v1/crawl", request))

    async def crawl_status(self, job_id: str) -> CrawlResult:
        return CrawlResult.model_validate(await self.request("GET", _job_path(job_id)))

    async def crawl_report(self, request: CrawlRequest) -> CrawlReport:
        return CrawlReport.model_validate(await self.request("POST", "/v1/crawl/report", request))

    async def crawl_status_report(self, job_id: str) -> CrawlReport:
        return CrawlReport.model_validate(await self.request("GET", _job_path(job_id) + "/report"))


def _job_path(job_id: str) -> str:
    # IDs are generated as UUID hex; refuse path/query injection at this boundary.
    if len(job_id) != 32 or any(char not in "0123456789abcdef" for char in job_id):
        raise ValueError("Invalid crawl job id")
    return f"/v1/jobs/{job_id}"


async def _request_once(method: str, endpoint: str, body: Frozen | None) -> object:
    client = ServiceClient()
    # request() verifies the daemon on every attempt. A one-shot CLI needs no earlier probe.
    async with client._http:
        return await client.request(method, endpoint, body)


def request_sync(method: str, endpoint: str, body: Frozen | None = None) -> object:
    """CLI boundary: one event loop and one connection for a command."""
    try:
        return asyncio.run(_request_once(method, endpoint, body))
    except ValidationError as exc:
        raise ServiceError("Invalid daemon response") from exc


async def reply_once(name: str, call: ReplyCall) -> Reply:
    client = ServiceClient()
    # The request checks the installed daemon already.
    async with client._http:
        return await client.reply(name, call)


async def catalog_once(tool_set: ToolSet) -> ToolCatalog:
    client = ServiceClient()
    async with client._http:
        return await client.tool_catalog(tool_set)
