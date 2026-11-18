"""Capped HTTP/2 reads with explicit redirect admission, plus replayable bytes."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

from hearth import __version__
from hearth.egress.transport import RoutedTransport, check_response_peer
from hearth.engine.detect import detect
from hearth.engine.request_feedback import RequestFeedback
from hearth.ports import Gatekeeper
from hearth.request_budget import current_budget, dispatch_trace, network_slot

PDF_CAP = 50 * 1024 * 1024
TEXT_CAP = 5 * 1024 * 1024
ResourceKind = Literal["pdf", "html", "text", "json", "xml", "binary"]


class _RawMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class RawResource:
    url: str
    final_url: str
    status: int
    headers: Mapping[str, str]
    body: bytes
    fetched_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "headers",
            MappingProxyType(
                {
                    k.lower(): v
                    for k, v in self.headers.items()
                    if k.lower() not in {"set-cookie", "cookie", "authorization"}
                }
            ),
        )

    def save(self, prefix: Path) -> None:
        prefix.parent.mkdir(parents=True, exist_ok=True)
        prefix.with_suffix(".bin").write_bytes(self.body)
        prefix.with_suffix(".json").write_text(
            json.dumps(
                {
                    "url": self.url,
                    "final_url": self.final_url,
                    "status": self.status,
                    "headers": dict(self.headers),
                    "fetched_at": self.fetched_at.isoformat(),
                }
            )
        )

    @classmethod
    def load(cls, prefix: Path) -> RawResource:
        meta = _RawMeta.model_validate_json(prefix.with_suffix(".json").read_text())
        return cls(**meta.model_dump(), body=prefix.with_suffix(".bin").read_bytes())


def looks_direct(url: str) -> bool:
    parts = urlsplit(url)
    suffixes = (
        ".pdf",
        ".txt",
        ".json",
        ".xml",
        ".csv",
        ".md",
        ".yaml",
        ".yml",
        ".log",
        ".rss",
        ".atom",
        ".docx",
        ".pptx",
        ".xlsx",
    )
    return (
        parts.path.lower().endswith(suffixes)
        or "/pdf/" in parts.path.lower()
        or parts.hostname
        in {"raw.githubusercontent.com", "raw.github.com", "gist.githubusercontent.com"}
    )


def content_kind(body: bytes, content_type: str) -> ResourceKind:
    content_type = content_type.lower().split(";")[0].strip()
    prefix = body[:1024].lstrip().lower()
    if prefix.startswith(b"%pdf-") or content_type == "application/pdf":
        return "pdf"
    if content_type in {"text/html", "application/xhtml+xml"} or prefix.startswith(
        (b"<!doctype html", b"<html")
    ):
        return "html"
    if content_type.endswith("+json") or content_type == "application/json":
        return "json"
    if content_type.endswith("+xml") or content_type in {"application/xml", "text/xml"}:
        return "xml"
    if content_type.startswith("text/") or content_type in {
        "application/javascript",
        "application/x-yaml",
    }:
        return "text"
    return "binary"


class DirectClient:
    def __init__(
        self, gate: Gatekeeper, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.gate = gate
        self.client = httpx.AsyncClient(
            http2=True,
            follow_redirects=False,
            transport=transport if transport is not None else RoutedTransport(gate),
            trust_env=False,
            headers={"User-Agent": f"hearth/{__version__}", "Accept-Encoding": "identity"},
        )

    async def __aenter__(self) -> DirectClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self.client.aclose()

    async def fetch(
        self,
        url: str,
        *,
        timeout: float,  # noqa: ASYNC109 - forwarded HTTP transport timeout
        max_bytes: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> RawResource:
        current = url
        for _ in range(11):
            # Credentials are scoped to the initial origin, never forwarded by a redirect.
            same_origin = urlsplit(current)[:2] == urlsplit(url)[:2]
            request_headers = {
                k: v
                for k, v in (headers or {}).items()
                if same_origin or k.lower() not in {"authorization", "cookie"}
            }
            raw = await self._request(current, timeout, max_bytes, request_headers)
            if (
                300 <= raw.status < 400
                and raw.headers.get("location")
                and "retry-after" not in raw.headers
            ):
                current = urljoin(current, raw.headers["location"])
                continue
            return RawResource(
                url, raw.final_url, raw.status, raw.headers, raw.body, raw.fetched_at
            )
        raise ValueError("Too many redirects (limit 10)")

    async def _request(
        self, url: str, transport_timeout: float, max_bytes: int | None, headers: Mapping[str, str]
    ) -> RawResource:
        async with network_slot(self.gate, url) as lease:
            admission = lease.admission
            if not admission.allowed:
                raise PermissionError(admission.reason or "Redirect denied by policy")
            feedback = RequestFeedback(self.gate, url, current_budget.get())
            try:
                async with self.client.stream(
                    "GET",
                    url,
                    timeout=transport_timeout,
                    headers=headers,
                    extensions={"trace": dispatch_trace(lease)},
                ) as response:
                    # Custom transports may omit trace events; a response also proves dispatch.
                    await lease.acknowledge()
                    self.check_peer(response)
                    feedback.headers(response.headers)
                    body = (
                        b""
                        if response.is_redirect and response.headers.get("location")
                        else await _read_body(response, max_bytes)
                    )
                    raw = RawResource(
                        url,
                        str(response.url),
                        response.status_code,
                        dict(response.headers),
                        body,
                        datetime.now(UTC),
                    )
                verdict = detect(
                    raw.status,
                    raw.headers,
                    raw.final_url,
                    "",
                    body.decode("utf-8", errors="replace")
                    if content_kind(body, raw.headers.get("content-type", ""))
                    not in {"pdf", "binary"}
                    else "",
                    "",
                )
                feedback.record(
                    "blocked" if raw.status in {401, 403, 406, 429} else verdict.status,
                    raw.status,
                )
                return raw
            except BaseException as exc:
                feedback.failure(exc)
                raise

    def check_peer(self, response: httpx.Response) -> None:
        check_response_peer(self.gate, response)


async def _read_body(response: httpx.Response, max_bytes: int | None) -> bytes:
    # Refuse encoding before HTTPX can inflate a compressed chunk beyond our cap.
    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise httpx.DecodingError("Encoded HTTP responses are refused")
    chunks = bytearray()
    kind = content_kind(b"", response.headers.get("content-type", ""))
    cap = max_bytes or (PDF_CAP if kind == "pdf" else TEXT_CAP)
    stream = (
        response.aiter_bytes(64 * 1024)
        if response.is_stream_consumed
        else response.aiter_raw(64 * 1024)
    )
    async for chunk in stream:
        if not chunks and chunk.lstrip().startswith(b"%PDF-") and max_bytes is None:
            cap = PDF_CAP
        if len(chunks) + len(chunk) > cap:
            raise ValueError(f"Response exceeds size cap of {cap} bytes")
        chunks.extend(chunk)
    return bytes(chunks)
