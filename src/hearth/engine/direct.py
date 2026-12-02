"""Capped HTTP/2 reads with explicit redirect admission, plus replayable bytes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

from hearth import __version__
from hearth.egress.transport import RoutedTransport, check_response_peer
from hearth.engine.detect import detect
from hearth.engine.inflate import REFUSED, Inflate, body_encoding
from hearth.engine.request_feedback import RequestFeedback
from hearth.ports import DispatchLease, Gatekeeper
from hearth.request_budget import current_budget, dispatch_trace, network_slot

PDF_CAP = 50 * 1024 * 1024
TEXT_CAP = 5 * 1024 * 1024
JSON_ERROR_CAP = 8 * 1024
PUBLIC_HTML_ACCEPT = "text/html, application/xhtml+xml"
PUBLIC_HTML_CAP = 512 * 1024
_WIRE_HEADERS = frozenset({"content-encoding", "content-length"})
# Block detection over a large body runs in a worker thread: on the 39 MB npm document for
# vite it took 3.1 s (measured 2026-11-18), which stalled the daemon's event loop.
DETECT_INLINE_BYTES = 1024 * 1024
ResourceKind = Literal["pdf", "html", "text", "json", "xml", "binary"]


class BodyTooLarge(ValueError):
    """The response exceeded its configured transfer limit."""


class UnusablePublicBody(ValueError):
    """A successful document response cannot be used for static extraction or browser replay."""


def public_rate_limit(status: int, headers: Mapping[str, str]) -> bool:
    return (
        status == 429
        or "retry-after" in headers
        or any(
            name.startswith(("x-ratelimit-", "ratelimit-", "x-rate-limit-"))
            and name.endswith("remaining")
            and value.strip() == "0"
            for name, value in headers.items()
        )
    )


def varies_on_accept(status: int, headers: Mapping[str, str]) -> bool:
    return (
        status == 406
        and headers.get("content-type", "").partition(";")[0].strip().lower() == "text/plain"
        and "accept" in {token.strip().lower() for token in headers.get("vary", "").split(",")}
        and headers.get("cf-mitigated", "").lower() != "challenge"
    )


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
    # Permission is minted only from an in-flight public HTTP response, before redaction.
    # Stored captures and reconstructed resources never authorize a browser handoff.
    render_reusable: bool = False
    # For a cached workbook, the original and final addresses must cover every hop.
    redirect_count: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "headers",
            MappingProxyType(
                {
                    k.lower(): v
                    for k, v in self.headers.items()
                    if k.lower() not in {"set-cookie", "set-cookie2", "cookie", "authorization"}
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
        ".zip",
        ".csv.gz",
        ".tsv",
        ".tsv.gz",
        ".txt.gz",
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
    # Plain text can itself be an HTML source example. Chrome shows its literal characters.
    if content_type in {"text/html", "application/xhtml+xml"} or (
        content_type != "text/plain" and prefix.startswith((b"<!doctype html", b"<html"))
    ):
        return "html"
    if content_type.endswith("+json") or content_type == "application/json":
        return "json"
    if content_type.endswith("+xml") or content_type in {"application/xml", "text/xml"}:
        return "xml"
    # SDMX services label CSV application/vnd.sdmx.data+csv; it was saved as binary (OECD).
    if (
        content_type.startswith("text/")
        or content_type.endswith("+csv")
        or content_type
        in {
            "application/javascript",
            "application/yaml",
            "application/x-yaml",
            "application/csv",
            "application/x-csv",
        }
    ):
        return "text"
    return "binary"


class DirectClient:
    _public_html = False  # Other admitted transports also reuse the redirect loop.
    _plain_attempt = False  # So do they for the pacing feedback (request_feedback.py).

    def __init__(
        self,
        gate: Gatekeeper,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        public_html: bool = False,
        html_cap: int = PUBLIC_HTML_CAP,
        data_only: bool = False,
        plain_attempt: bool = False,
    ) -> None:
        self.gate = gate
        self._public_html = public_html
        self._data_only = data_only
        # HTTP first's plain request: a refusal sends the page to the browser and does not
        # slow the host (request_feedback.pacing_status).
        self._plain_attempt = plain_attempt
        # The static reader's structural limits set the default; the HTTP-first read
        # (engine/http_first) builds a full tree and takes larger pages.
        self._html_cap = html_cap
        headers = {"User-Agent": f"hearth/{__version__}", "Accept-Encoding": "identity"}
        if public_html:
            headers["Accept"] = PUBLIC_HTML_ACCEPT
        self.client = httpx.AsyncClient(
            http2=True,
            follow_redirects=False,
            transport=transport if transport is not None else RoutedTransport(gate),
            trust_env=False,
            headers=headers,
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=())) if public_html else None,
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
        visited: set[str] = set()
        for hop in range(11):
            if self._public_html:
                network_url = urldefrag(current).url
                if network_url in visited:
                    raise ValueError("Public HTTP redirect loop")
                visited.add(network_url)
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
                and not (
                    self._public_html
                    and (
                        public_rate_limit(raw.status, raw.headers)
                        or raw.headers.get("cf-mitigated", "").lower() == "challenge"
                    )
                )
            ):
                current = urljoin(current, raw.headers["location"])
                continue
            return RawResource(
                url,
                raw.final_url,
                raw.status,
                raw.headers,
                raw.body,
                raw.fetched_at,
                render_reusable=raw.render_reusable and hop == 0 and url == raw.final_url,
                redirect_count=hop,
            )
        raise ValueError("Too many redirects (limit 10)")

    async def _request(
        self,
        url: str,
        transport_timeout: float,
        max_bytes: int | None,
        headers: Mapping[str, str],
    ) -> RawResource:
        async with network_slot(self.gate, url) as lease:
            admission = lease.admission
            if not admission.allowed:
                raise PermissionError(admission.reason or "Redirect denied by policy")
            if self._data_only and not admission.retry_on_block:
                raise UnusablePublicBody("Host policy keeps this address on its ordinary reader")
            budget = current_budget.get()
            feedback = RequestFeedback(self.gate, url, budget, plain=self._plain_attempt)
            try:
                with budget.timing.site.measure() if budget else nullcontext():
                    raw = await self._transfer(
                        url,
                        transport_timeout,
                        max_bytes,
                        headers,
                        lease,
                        feedback,
                    )
                verdict = await _judge(raw)
                feedback.record(
                    "blocked" if raw.status in {401, 403, 406, 429} else verdict, raw.status
                )
                return raw
            except BaseException as exc:
                feedback.failure(exc)
                raise

    async def fetch_data(
        self,
        url: str,
        *,
        timeout: float,  # noqa: ASYNC109 - forwarded transport timeout
    ) -> RawResource:
        """One identified request; a redirect is left for the ordinary reader."""
        return await self._request(url, timeout, None, {"Accept": "*/*"})

    async def _transfer(
        self,
        url: str,
        timeout_s: float,
        max_bytes: int | None,
        headers: Mapping[str, str],
        lease: DispatchLease,
        feedback: RequestFeedback,
    ) -> RawResource:
        async with self.client.stream(
            "GET",
            url,
            timeout=timeout_s,
            headers=headers,
            extensions={"trace": dispatch_trace(lease)},
        ) as response:
            # Custom transports may omit trace events; a response also proves dispatch.
            await lease.acknowledge()
            self.check_peer(response)
            feedback.headers(response.status_code, response.headers)
            body = await self._body(response, max_bytes)
            return RawResource(
                url,
                str(response.url),
                response.status_code,
                decoded_headers(response.headers) if body else dict(response.headers),
                body,
                datetime.now(UTC),
                render_reusable=self._public_html and _may_render_response(response, body),
            )

    async def _body(self, response: httpx.Response, max_bytes: int | None) -> bytes:
        if response.is_redirect and response.headers.get("location"):
            return b""
        kind = content_kind(b"", response.headers.get("content-type", ""))
        if (
            (self._public_html or self._data_only)
            and response.status_code == 404
            and kind == "json"
        ):
            # A small API error can explain an empty search. Its body is optional evidence.
            return await _json_error_body(response, max_bytes)
        if self._data_only:
            return (
                await _read_body(response, TEXT_CAP)
                if response.status_code == 200 and kind in {"json", "text", "xml"}
                else b""
            )
        elif self._public_html:
            return await _public_body(response, max_bytes, self._html_cap)
        else:
            return await _read_body(response, max_bytes)

    def check_peer(self, response: httpx.Response) -> None:
        check_response_peer(self.gate, response)


async def _judge(raw: RawResource) -> str:
    kind = content_kind(raw.body, raw.headers.get("content-type", ""))
    text = raw.body.decode("utf-8", errors="replace") if kind not in {"pdf", "binary"} else ""
    judge = partial(detect, raw.status, raw.headers, raw.final_url, "", text, "")
    verdict = await asyncio.to_thread(judge) if len(raw.body) > DETECT_INLINE_BYTES else judge()
    return verdict.status


async def _json_error_body(response: httpx.Response, max_bytes: int | None) -> bytes:
    if public_rate_limit(404, response.headers) or response.headers.get("cf-mitigated"):
        return b""
    try:
        return await _read_body(response, min(max_bytes or JSON_ERROR_CAP, JSON_ERROR_CAP))
    except (
        BodyTooLarge,
        httpx.DecodingError,
        httpx.RemoteProtocolError,
        httpx.ReadError,
        httpx.ReadTimeout,
    ):
        return b""


async def decoded(response: httpx.Response, wire_cap: int) -> AsyncGenerator[bytes]:
    """The body in pieces: as sent, or a gzip or deflate body decoded (engine/inflate.py).

    The caller's cap stops a decoded body as it stops one sent whole; the bytes on the wire
    may not pass `wire_cap` either. Any other encoding is refused before HTTPX can inflate
    it, and so is an encoded body HTTPX has already read and inflated whole.
    """
    encoding = body_encoding(response.headers)
    if encoding != "identity" and response.is_stream_consumed:
        raise httpx.DecodingError(REFUSED)
    if encoding == "identity":
        stream = (
            response.aiter_bytes(64 * 1024)
            if response.is_stream_consumed
            else response.aiter_raw(64 * 1024)
        )
        async for chunk in stream:
            yield chunk
        return
    inflate, received = Inflate(encoding), 0
    async for chunk in response.aiter_raw(64 * 1024):
        received += len(chunk)
        if received > wire_cap:
            raise BodyTooLarge(f"Response exceeds size cap of {wire_cap} bytes")
        for piece in inflate.pieces(chunk):
            yield piece
    inflate.finish()


def decoded_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """A decoded body's headers: its encoding and wire length no longer describe it."""
    if headers.get("content-encoding", "identity").strip().lower() in {"", "identity"}:
        return dict(headers)
    return {k: v for k, v in headers.items() if k.lower() not in _WIRE_HEADERS}


async def _read_body(
    response: httpx.Response, max_bytes: int | None, *, defer_mislabeled_html: bool = False
) -> bytes:
    chunks = bytearray()
    content_type = response.headers.get("content-type", "")
    kind = content_kind(b"", content_type)
    cap = max_bytes or (PDF_CAP if kind == "pdf" else TEXT_CAP)
    # A compressed body may send no more bytes than the largest cap it could get.
    async with aclosing(decoded(response, max_bytes or PDF_CAP)) as stream:
        async for chunk in stream:
            if (
                not chunks
                and defer_mislabeled_html
                and kind != "html"
                and content_kind(chunk, content_type) == "html"
            ):
                raise UnusablePublicBody("HTML body was served with a non-HTML content type")
            if not chunks and chunk.lstrip().startswith(b"%PDF-") and max_bytes is None:
                cap = PDF_CAP
            if len(chunks) + len(chunk) > cap:
                raise BodyTooLarge(f"Response exceeds size cap of {cap} bytes")
            chunks.extend(chunk)
    return bytes(chunks)


async def _public_body(
    response: httpx.Response, max_bytes: int | None, html_cap: int = PUBLIC_HTML_CAP
) -> bytes:
    headers = response.headers
    if varies_on_accept(response.status_code, headers) and not public_rate_limit(
        response.status_code, headers
    ):
        # A short "Not Acceptable" response can mean our HTML Accept header was declined.
        try:
            return await _read_body(response, 1024)
        except (BodyTooLarge, httpx.DecodingError):
            return b""
    if (
        (response.status_code >= 400 and response.status_code not in {400, 405, 415})
        or public_rate_limit(response.status_code, headers)
        or headers.get("cf-mitigated", "").lower() == "challenge"
    ):
        return b""  # Explicit HTTP refusals are recorded even when their bodies cannot be decoded.
    if content_kind(b"", headers.get("content-type", "")) == "html":
        cap = min(max_bytes or html_cap, html_cap)
        try:
            declared = int(headers.get("content-length", "0"))
        except ValueError:
            declared = 0  # The streaming limit still applies to untrusted length headers.
        if declared > cap:
            raise BodyTooLarge(f"Response exceeds size cap of {cap} bytes")
        max_bytes = cap
    try:
        return await _read_body(
            response, max_bytes, defer_mislabeled_html=response.status_code == 200
        )
    except (httpx.ReadError, httpx.RemoteProtocolError) as exc:
        if response.status_code != 200:
            raise
        raise UnusablePublicBody("Incomplete public HTTP response body") from exc


def _may_render_response(response: httpx.Response, body: bytes) -> bool:
    headers = response.headers
    vary = {name.strip().lower() for name in headers.get("vary", "").split(",") if name.strip()}
    directives = {
        entry.partition("=")[0].strip().lower()
        for entry in headers.get("cache-control", "").split(",")
    }
    # Chrome must issue its own request if the representation depends on browser identity
    # or carries session state. Security headers on eligible responses travel with the HTML.
    return (
        response.status_code == 200
        and bool(body)
        and headers.get("content-type", "").partition(";")[0].strip().lower() == "text/html"
        and headers.get("content-encoding", "identity").strip().lower() == "identity"
        and not any(
            name in headers
            for name in ("set-cookie", "set-cookie2", "content-range", "www-authenticate")
        )
        and "attachment" not in headers.get("content-disposition", "").lower()
        and vary <= {"accept-encoding"}
        and not directives.intersection({"private", "no-store", "no-cache"})
        and "no-cache" not in headers.get("pragma", "").lower()
    )
