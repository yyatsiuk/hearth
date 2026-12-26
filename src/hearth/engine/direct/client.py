"""Capped HTTP/2 reads with explicit redirect admission, plus replayable bytes."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing, nullcontext
from datetime import UTC, datetime
from functools import partial
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Literal
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from hearth import __version__
from hearth.egress.transport import RoutedTransport, check_response_peer
from hearth.engine.detect.verdict import detect
from hearth.engine.direct.arrival import arrival, cut_in_time
from hearth.engine.direct.inflate import REFUSED, Inflate, body_encoding
from hearth.engine.direct.second_connection import SecondConnection
from hearth.engine.direct.unfinished import (
    FILE_CAP,
    Cut,
    Piece,
    sent_whole,
    unfinished_files,
    whole_or_part,
)
from hearth.engine.table.delimited import names_data_file
from hearth.policy.throttle import asks_to_wait
from hearth.ports import DispatchLease, Gatekeeper
from hearth.raw_resource import RawResource as RawResource  # noqa: PLC0414 - preserve the reader API
from hearth.reading.request_budget import current_budget, dispatch_trace, network_slot
from hearth.reading.request_feedback import RequestFeedback
from hearth.reading.timing import Download, Gathered
from hearth.request_context import checking_page_date, plain_sent

PDF_CAP = FILE_CAP
TEXT_CAP = 5 * 1024 * 1024
PICTURE_CAP = 32 * 1024 * 1024  # A camera's photo or a scanned page (pdf/image_file.py).
# Reports and decks with pictures are 10 to 60 MB; their pictures are never inflated.
OFFICE_CAP = 64 * 1024 * 1024
JSON_ERROR_CAP = 8 * 1024
# XLSX and CSV are left out: the table reader takes them past the text limit.
_OFFICE_SUFFIXES = (
    ".docx",
    ".pptx",
    ".odt",
    ".odp",
    ".ods",
    ".xls",
    ".epub",
    ".doc",
    ".ppt",
    ".rtf",
)
_OFFICE_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.oasis.opendocument.presentation",
        "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "application/msword",
        "application/epub+zip",
        "application/rtf",
        "text/rtf",
    }
)
# A file that is whole this long before the deadline can still be parsed in part.
_LATEST_S = 0.7
PUBLIC_HTML_ACCEPT = "text/html, application/xhtml+xml"
PUBLIC_HTML_CAP = 512 * 1024
_WIRE_HEADERS = frozenset({"content-encoding", "content-length"})
# Block detection over a large body runs in a worker thread: on the 39 MB npm document for
# vite it took 3.1 s (measured 2026-11-18), which stalled the daemon's event loop.
DETECT_INLINE_BYTES = 1024 * 1024
ResourceKind = Literal["pdf", "html", "text", "json", "xml", "binary"]


class BodyTooLarge(ValueError):
    """The response exceeded its configured transfer limit."""


def size_cap(content_type: str, url: str = "", disposition: str = "") -> int:
    """The most a response of this media type may send; a picture drawn in SVG is text.

    Many servers call an office file a generic type, so its address counts too.
    """
    mime = content_type.partition(";")[0].strip().lower()
    if mime == "application/pdf":
        return PDF_CAP
    if mime.startswith("image/") and not mime.endswith("xml"):
        return PICTURE_CAP
    path = urlsplit(url).path
    if mime in {"text/html", "application/xhtml+xml"} or names_data_file(mime, disposition, path):
        return TEXT_CAP
    office = mime in _OFFICE_TYPES or path.lower().endswith(_OFFICE_SUFFIXES)
    return OFFICE_CAP if office else TEXT_CAP


class DataFile(BodyTooLarge):
    """A page read met a data file over its limit: the table reader takes it (ladder/public.py)."""

    def __init__(self) -> None:
        super().__init__(f"Response exceeds size cap of {TEXT_CAP} bytes (a data file)")


def data_file(status: int, headers: Mapping[str, str], url: str) -> bool:
    return status == 200 and names_data_file(
        headers.get("content-type", ""),
        headers.get("content-disposition", ""),
        urlsplit(url).path,
    )


class UnusablePublicBody(ValueError):
    """A successful document response cannot be used for static extraction or browser replay."""


def varies_on_accept(status: int, headers: Mapping[str, str]) -> bool:
    return (
        status == 406
        and headers.get("content-type", "").partition(";")[0].strip().lower() == "text/plain"
        and "accept" in {token.strip().lower() for token in headers.get("vary", "").split(",")}
        and headers.get("cf-mitigated", "").lower() != "challenge"
    )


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
        ".xls",
        ".ods",
        ".odt",
        ".odp",
        ".epub",
        ".ipynb",
        ".zip",
        ".csv.gz",
        ".tsv",
        ".tsv.gz",
        ".txt.gz",
        *(".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff"),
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
    # An old Excel file or a ZIP package called text/csv or text/plain is still binary.
    packed = body.startswith((b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", b"PK\x03\x04", b"{\\rtf"))
    if (
        (content_type.startswith("text/") and not packed)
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
        async def ask(piece: Piece | None) -> RawResource:
            asked = piece.headers() if piece else headers or {}
            return await self._follow(url, timeout, max_bytes, asked)

        files = unfinished_files.get()
        if files is None or self._public_html or self._data_only or headers or max_bytes:
            return await ask(None)
        raw = await whole_or_part(files, url, ask)
        assert raw is not None  # `ask` always gives the answer it got.
        return raw

    async def _follow(
        self,
        url: str,
        transport_timeout: float,
        max_bytes: int | None,
        headers: Mapping[str, str],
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
            # A date probe cannot establish the original page's date on another origin.
            if not same_origin and self._plain_attempt and checking_page_date.get():
                raise UnusablePublicBody("Date probe left the original origin")
            request_headers = {
                k: v
                for k, v in headers.items()
                if same_origin or k.lower() not in {"authorization", "cookie"}
            }
            raw = await self._request(current, transport_timeout, max_bytes, request_headers)
            # A redirect with Retry-After is followed after its wait: _transfer paused the
            # address it names, so the next request waits inside its deadline or is refused
            # as a pause that outlasts the read (policy/throttle.py asks_to_wait).
            if (
                300 <= raw.status < 400
                and raw.headers.get("location")
                and not (
                    self._public_html and raw.headers.get("cf-mitigated", "").lower() == "challenge"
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
                missing=raw.missing,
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
            probe = self._data_only or (self._plain_attempt and checking_page_date.get())
            if probe and not admission.retry_on_block:
                raise UnusablePublicBody("Host policy keeps this address on its ordinary reader")
            budget = current_budget.get()
            feedback = RequestFeedback(self.gate, url, budget, plain=self._plain_attempt)
            if (sent := plain_sent.get()) is not None:
                sent.set()  # the host's queue has let it go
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
        lease.expect_reply()
        async with self.client.stream(
            "GET",
            url,
            timeout=timeout_s,
            headers=headers,
            extensions={"trace": dispatch_trace(lease)},
        ) as response:
            lease.answered()
            # Custom transports may omit trace events; a response also proves dispatch.
            await lease.acknowledge()
            self.check_peer(response)
            target = redirect_target(url, response.status_code, response.headers)
            feedback.headers(response.status_code, response.headers, responding_url=target)
            missing = None
            try:
                body = (
                    b""
                    if sent_whole(headers, response.status_code)
                    else await self._body(response, max_bytes)
                )
            except Cut as cut:
                body = cut.body
                if response.status_code == 200:  # A 206 says itself what it was to bring.
                    missing = cut.missing
            return RawResource(
                url,
                str(response.url),
                response.status_code,
                decoded_headers(response.headers) if body else dict(response.headers),
                body,
                datetime.now(UTC),
                render_reusable=self._public_html and _may_render_response(response, body),
                missing=missing,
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
            if not data_file(response.status_code, response.headers, str(response.url)):
                return await _public_body(response, max_bytes, self._html_cap)
            # Said by the headers, so that a long file is not downloaded once for nothing.
            size = response.headers.get("content-length", "")
            if size.isdecimal() and int(size) > TEXT_CAP:
                raise DataFile
            try:
                return await _public_body(response, max_bytes, self._html_cap)
            except BodyTooLarge as exc:
                raise DataFile from exc
        else:
            return await _read_body(
                response, max_bytes, helped=self.gate if max_bytes is None else None
            )

    def check_peer(self, response: httpx.Response) -> None:
        check_response_peer(self.gate, response)


def _asks_to_wait(response: httpx.Response) -> bool:
    headers = response.headers
    return asks_to_wait(response.status_code, headers.get("retry-after"), headers)


def redirect_target(url: str, status: int, headers: Mapping[str, str]) -> str | None:
    """The address a redirect sends the client to: its Retry-After is a wait before that request."""
    location = headers.get("location")
    return urljoin(url, location) if location and 300 <= status < 400 else None


async def _judge(raw: RawResource) -> str:
    kind = content_kind(raw.body, raw.headers.get("content-type", ""))
    text = raw.body.decode("utf-8", errors="replace") if kind not in {"pdf", "binary"} else ""
    judge = partial(detect, raw.status, raw.headers, raw.final_url, "", text, "")
    verdict = await asyncio.to_thread(judge) if len(raw.body) > DETECT_INLINE_BYTES else judge()
    return verdict.status


async def _json_error_body(response: httpx.Response, max_bytes: int | None) -> bytes:
    if _asks_to_wait(response) or response.headers.get("cf-mitigated"):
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
    """The body in pieces: as sent, or a gzip or deflate body decoded (engine/direct/inflate.py).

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
    response: httpx.Response,
    max_bytes: int | None,
    *,
    defer_mislabeled_html: bool = False,
    helped: Gatekeeper | None = None,
) -> bytes:
    """The body within its cap. With `helped` a slow PDF may be cut in time to read what came,
    and get a second connection."""
    chunks = Gathered()
    content_type = response.headers.get("content-type", "")
    kind = content_kind(b"", content_type)
    cap = max_bytes or size_cap(
        content_type, str(response.url), response.headers.get("content-disposition", "")
    )
    budget = current_budget.get()
    declared = response.headers.get("content-length", "")
    total = int(declared) if declared.isdecimal() else None
    watched = second = None
    if helped and unfinished_files.get() is not None:
        watched = arrival(response.status_code, response.headers, budget, _LATEST_S)
        if watched:
            second = SecondConnection(helped, str(response.url), response.headers, watched)
    part = watched is not None and response.status_code == 206  # Of a PDF: nothing else is held.
    if part:
        cap = PDF_CAP
    pdf = part
    # A compressed body may send no more bytes than the largest cap it could get.
    async with (
        aclosing(decoded(response, max_bytes or PDF_CAP)) as stream,
        cut_in_time(watched, chunks, second) as came,
    ):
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
            if not chunks and budget and (part or chunk.startswith(b"%PDF-")):
                pdf = True
                budget.timing.file = (
                    watched.download(chunks)
                    if watched
                    else Download(chunks, total, time.monotonic())
                )
            chunks.extend(chunk)
            if pdf:
                came()
    if budget:
        budget.timing.file = None  # the whole file is here
    return bytes(chunks)


async def _public_body(
    response: httpx.Response, max_bytes: int | None, html_cap: int = PUBLIC_HTML_CAP
) -> bytes:
    headers = response.headers
    if varies_on_accept(response.status_code, headers) and not _asks_to_wait(response):
        # A short "Not Acceptable" response can mean our HTML Accept header was declined.
        try:
            return await _read_body(response, 1024)
        except (BodyTooLarge, httpx.DecodingError):
            return b""
    if (
        (response.status_code >= 400 and response.status_code not in {400, 405, 415})
        or _asks_to_wait(response)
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
