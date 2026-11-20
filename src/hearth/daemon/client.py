"""Thin HTTP-over-UDS clients; no engine, browser or server imports."""

import asyncio
from types import TracebackType
from typing import Self

import httpx
from pydantic import TypeAdapter, ValidationError

from hearth.changes.models import ChangesReport
from hearth.daemon.http import MAX_SERVICE_BYTES, BoundedTransport
from hearth.daemon.lifecycle import DaemonUnavailable, ensure_running, presented_policy_hash
from hearth.daemon.paths import paths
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
            timeout=130,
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
        try:
            response = await self._request_with_retry(method, endpoint, body, headers or {})
            if response.is_error:
                raise ServiceError(
                    f"Daemon request failed ({response.status_code}): {response.text[:1000]}",
                    response.status_code,
                )
            data: object = response.json()
            return data
        except PolicyError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise DaemonUnavailable(f"Daemon connection failed: {type(exc).__name__}") from exc

    async def _request_with_retry(
        self, method: str, endpoint: str, body: Frozen | None, headers: dict[str, str]
    ) -> httpx.Response:
        payload = body.model_dump(mode="json") if body else None
        for attempt in range(2):
            # Long-lived clients can reconnect to a daemon replaced by another policy's client.
            await ensure_running()
            expected = await presented_policy_hash()
            try:
                response = await self._http.request(
                    method,
                    endpoint,
                    json=payload,
                    headers={**headers, "X-Hearth-Policy": expected},
                )
                if response.headers.get("X-Hearth-Policy-Mismatch") == "1" and not attempt:
                    continue  # Explicit refusal happened before any side effect; safe to retry.
                return response
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # Only connection establishment is definitely before server execution.
                # Replaying a lost POST response could duplicate a running crawl.
                if attempt:
                    raise
        raise AssertionError("Retry loop exhausted")

    async def scrape(self, request: ScrapeRequest) -> Document:
        return Document.model_validate(await self.request("POST", "/v1/scrape", request))

    async def batch(self, request: BatchRequest) -> tuple[Document, ...]:
        return TypeAdapter(tuple[Document, ...]).validate_python(
            await self.request("POST", "/v1/batch", request)
        )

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
        return EvidenceAnswer.model_validate(await self.request("POST", "/v1/evidence", request))

    async def search(self, request: SearchRequest) -> SearchResponse:
        return SearchResponse.model_validate(await self.request("POST", "/v1/search", request))

    async def search_engines(self) -> tuple[str, ...]:
        return TypeAdapter(tuple[str, ...]).validate_python(
            await self.request("GET", "/v1/search/engines")
        )

    async def batch_search(self, request: BatchSearchRequest) -> tuple[SearchResponse, ...]:
        return TypeAdapter(tuple[SearchResponse, ...]).validate_python(
            await self.request("POST", "/v1/batch-search", request)
        )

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
