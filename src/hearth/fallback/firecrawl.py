"""Opt-in Firecrawl recovery with bounded responses and conservative credit accounting."""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, nullcontext
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from hearth.config.credentials import load_api_key
from hearth.config.fallback import FirecrawlSettings
from hearth.egress.transport import RoutedTransport, check_response_peer
from hearth.fallback.credit_usage import Balance, balance_delta, read_balance
from hearth.fallback.credits import (
    CreditDispatch,
    CreditLedger,
    CreditLedgerError,
    CreditReservation,
)
from hearth.models import Document
from hearth.policy.gate import PolicyGate
from hearth.ports import DispatchLease, Gatekeeper
from hearth.reading.request_budget import RequestBudget, current_budget, network_slot

logger = logging.getLogger(__name__)
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
# A PDF is billed per parsed page: a 29-page file cost 29 credits against a 1-credit
# reservation (2026-12-08), so the cap did not hold. A read may spend up to a tenth of the cap.
_PDF_SHARE_OF_CAP = 10


class _Boundary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", strict=True, hide_input_in_errors=True)


class _Charges(_Boundary):
    creditsUsed: int | None = Field(default=None, ge=0, le=2**31 - 1)


class _ChargeData(_Boundary):
    metadata: _Charges | None = None


class _ChargeEnvelope(_Boundary):
    success: bool | None = None
    data: _ChargeData | None = None


class _Metadata(_Boundary):
    url: str | None = Field(default=None, max_length=8192)
    title: str | None = Field(default=None, max_length=4000)
    statusCode: int | None = Field(default=None, ge=100, le=599)
    # Page counts only label the reply; an unexpected type must not discard a paid read.
    numPages: object = None
    totalPages: object = None


class _Data(_Boundary):
    markdown: str | None = None
    metadata: _Metadata | None = None


class _Envelope(_Boundary):
    success: bool
    data: _Data | None = None


class _ResponseRefused(ValueError):
    """A bounded response cannot safely be decoded."""


class _PolicyRefused(PermissionError):
    """The API host or target is no longer admitted."""


class _PeerRefused(PermissionError):
    """The API response came from an unapproved connected address."""


class _CreditRefused(PermissionError):
    """Accounting changed while this request was queued."""


def _names_pdf(document: Document) -> bool:
    return any(
        urlsplit(url).path.casefold().endswith(".pdf") for url in (document.url, document.final_url)
    )


def page_bound(document: Document, cap: int) -> int:
    """The PDF pages a request may be charged for, which is also its reservation."""
    # Any URL can serve a PDF; one that does not name a file keeps the one-credit reservation.
    return max(1, cap // _PDF_SHARE_OF_CAP) if _names_pdf(document) else 1


def _cap_refusal(pages: int) -> str:
    if pages == 1:
        return "credit cap reached or credit accounting unavailable."
    return (
        f"credit cap reached: a PDF read can cost up to {pages} credits ({pages} pages), "
        "more than this month has left, or credit accounting is unavailable."
    )


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 1_000_000 else None


def _page_note(metadata: _Metadata, pages: int, pdf: bool) -> tuple[str, ...]:
    read, total = _count(metadata.numPages), _count(metadata.totalPages)
    if read is not None and total is not None and total > read:
        return (
            f"Firecrawl read {read} of {total} PDF pages; requests are capped at {pages} "
            "pages to bound credits.",
        )
    if pdf:
        return (f"Firecrawl read the PDF's text layer only, at most {pages} pages.",)
    return ()


def _reported_credits(body: bytes) -> int | None:
    try:
        parsed = _ChargeEnvelope.model_validate_json(body)
    except ValidationError:
        return None
    credits = parsed.data.metadata.creditsUsed if parsed.data and parsed.data.metadata else None
    return credits if credits is not None else 0 if parsed.success is False else None


def _failed(document: Document, reason: str) -> Document:
    warning = "Firecrawl fallback: " + reason
    diagnostics = document.diagnostics.model_copy(
        update={"warnings": (*document.diagnostics.warnings, warning)}
    )
    updates: dict[str, object] = {"diagnostics": diagnostics}
    if document.block:
        updates["block"] = document.block.model_copy(
            update={"suggestion": document.block.suggestion + " " + warning}
        )
    else:
        updates["error"] = (document.error + "; " if document.error else "") + warning
    return document.model_copy(update=updates)


def _recovered(
    original: Document, status: int, body: bytes, credits: int | None, key: SecretStr, pages: int
) -> Document:
    if credits is None:
        return _failed(original, "valid credit usage was not reported.")
    if not 200 <= status < 300:
        return _failed(original, f"API returned HTTP {status}; reported credits were recorded.")
    try:
        envelope = _Envelope.model_validate_json(body)
    except ValidationError:
        return _failed(original, "invalid response; reported credits were recorded.")
    reason = _content_failure(envelope, key)
    if reason:
        return _failed(original, reason)
    data = envelope.data
    assert data is not None and data.markdown is not None and data.metadata is not None
    metadata = data.metadata
    # Engine's package initializer imports this client; defer its shared content helpers.
    from hearth.engine.content import content_units  # noqa: PLC0415
    from hearth.engine.detect.verdict import detect  # noqa: PLC0415
    from hearth.engine.document.assemble import stats  # noqa: PLC0415
    from hearth.text.links import clean_url  # noqa: PLC0415

    # Provider success describes its request, not whether it reached the requested content.
    # Provider Markdown has no form. If it opens with the same verified button prompt
    # and still has only a few lines, the handoff returned the original wall.
    prompt = original.meta.get("check_prompt", "")
    echoed = False
    if prompt and content_units(data.markdown) <= 60:
        lines = iter(line.strip().casefold() for line in data.markdown.splitlines() if line.strip())
        first = next(lines)
        titles = {(name or "").casefold() for name in (original.title, metadata.title)}
        if first.strip("# ") in titles:
            first = next(lines, "")
        echoed = prompt.casefold() in first
    verdict = detect(
        metadata.statusCode,
        {},
        clean_url(metadata.url or "") or original.final_url,
        metadata.title or "",
        data.markdown,
        "",
        rendered=True,
        button_prompt=prompt if echoed else None,
        requested_url=original.url,
    )
    markdown = data.markdown if verdict.status == "ok" else ""
    warnings = (
        *original.diagnostics.warnings,
        *verdict.warnings,
        *_page_note(metadata, pages, _names_pdf(original)),
    )
    if verdict.status != "ok":
        warnings += (
            f"Firecrawl fallback returned {verdict.status}; reported credits were recorded.",
        )
    return original.model_copy(
        update={
            "status": verdict.status,
            "tier": "fallback",
            "http_status": metadata.statusCode,
            "title": metadata.title,
            "markdown": markdown,
            "meta": {"provider": "firecrawl", "credits_used": str(credits)},
            "stats": stats(markdown),
            "block": verdict.block,
            "error": None,
            "diagnostics": original.diagnostics.model_copy(
                update={"warnings": tuple(dict.fromkeys(warnings))}
            ),
            "links": (),
            "saved_path": None,
            "cached": False,
            "fetched_at": datetime.now(UTC),
        }
    )


def _content_failure(envelope: _Envelope, key: SecretStr) -> str | None:
    data = envelope.data
    if not envelope.success or data is None or data.metadata is None:
        return "provider did not return a successful document."
    status = data.metadata.statusCode
    if status is None or not 200 <= status < 300:
        return "target did not return a successful HTTP status."
    if data.markdown is None or not data.markdown.strip():
        return "provider returned no readable Markdown."
    if any(key.get_secret_value() in text for text in (data.markdown, data.metadata.title or "")):
        return "provider returned credential-bearing content; content discarded."
    return None


async def _policy_allows(admit: Callable[[], Awaitable[bool]] | None) -> bool:
    try:
        return admit is None or await admit()
    except Exception:
        # A supplied policy callback can raise with sensitive context; fail closed, never echo it.
        logger.warning("Firecrawl policy recheck failed")
        return False


async def _read_response(response: httpx.Response) -> bytes:
    # Refuse compression before decoding; compressed bytes do not bound expanded content.
    if response.headers.get("content-encoding", "identity").lower().strip() != "identity":
        raise _ResponseRefused()
    body = bytearray()
    chunks = (
        response.aiter_bytes(64 * 1024)
        if response.is_stream_consumed
        else response.aiter_raw(64 * 1024)
    )
    async for chunk in chunks:
        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
            raise _ResponseRefused()
        body.extend(chunk)
    return bytes(body)


class FirecrawlClient:
    def __init__(
        self,
        settings: FirecrawlSettings,
        ledger: CreditLedger | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        gate: Gatekeeper | None = None,
    ) -> None:
        self.settings = settings
        self.gate = gate
        if isinstance(gate, PolicyGate):
            gate.set_service_floor(settings.api_url, 7.5)
        self.ledger = ledger if ledger is not None else CreditLedger()
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            transport=RoutedTransport(gate)
            if gate is not None
            else httpx.AsyncHTTPTransport(retries=0),
        )

    async def recover(
        self,
        document: Document,
        *,
        timeout_s: float = 30,
        admit: Callable[[], Awaitable[bool]] | None = None,
    ) -> Document:
        if document.status != "blocked":
            return document
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("Fallback timeout must be finite and positive")
        key = await load_api_key(self.settings.credentials)
        if key is None:
            return _failed(document, "credentials are unavailable; no request sent.")
        pages = page_bound(document, self.settings.monthly_credit_cap)
        reservation = await self._reserve(pages)
        if reservation is None:
            return _failed(document, _cap_refusal(pages))
        budget = current_budget.get()
        reported: int | None = 0  # Policy refusal/cancellation before dispatch has known zero cost.
        result = document
        sent = False
        before: Balance | None = None
        provider_budget = RequestBudget(
            timeout_s, exclude_queue=bool(budget and budget.exclude_queue)
        )

        def sending(updated: CreditReservation, dispatched: bool | None) -> None:
            nonlocal reported, sent, reservation
            reservation = updated
            if dispatched is not False:
                reported = None
            if dispatched is True:
                sent = True

        try:
            async with provider_budget:
                before = await read_balance(
                    self._http,
                    self.settings.api_url,
                    key,
                    self.gate,
                    lambda: _policy_allows(admit),
                    self.ledger,
                )
                status, body = await self._request(
                    document.final_url, key, timeout_s, admit, sending, reservation
                )
                reported = _reported_credits(body)
                result = _recovered(document, status, body, reported, key, pages)
        except _PolicyRefused:
            reported, sent = 0, False
            result = _failed(document, "policy refused the request after pacing.")
        except _CreditRefused:
            reported, sent = 0, False
            result = _failed(document, _cap_refusal(pages))
        except CreditLedgerError:
            result = _failed(
                document,
                "credit accounting unavailable; request usage is unknown."
                if sent or reported is None
                else "credit accounting unavailable; no provider request sent.",
            )
        except _PeerRefused:
            result = _failed(document, "connected API peer was refused; credit usage is unknown.")
        except (TimeoutError, httpx.TimeoutException):
            result = _failed(
                document,
                "request timeout; no document recovered."
                if sent or reported is None
                else "policy timeout; no provider request sent.",
            )
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
            result = _failed(document, "HTTP request failed; no document recovered.")
        except _ResponseRefused:
            result = _failed(
                document, "response exceeded decoding limits; credit usage is unknown."
            )
        finally:
            recovered = (
                (result.ok and result.tier == "fallback" and bool(result.markdown.strip()))
                if sent
                else None
            )
            result = await self._finish(result, reservation, reported, recovered)
        if reported is None:
            result = await self._reconcile(result, reservation, before, key, admit, recovered)
        return result.model_copy(
            update={
                "diagnostics": result.diagnostics.model_copy(
                    update={
                        "attempts": result.diagnostics.attempts + int(sent),
                        "total_ms": result.diagnostics.total_ms
                        + int(provider_budget.active_s * 1000),
                    }
                )
            }
        )

    async def _reserve(self, pages: int) -> CreditReservation | None:
        budget = current_budget.get()
        with budget.queued() if budget else nullcontext():
            return await self.ledger.reserve(self.settings.monthly_credit_cap, credits=pages)

    async def _reconcile(
        self,
        document: Document,
        reservation: CreditReservation,
        before: Balance | None,
        key: SecretStr,
        admit: Callable[[], Awaitable[bool]] | None,
        recovered: bool | None,
    ) -> Document:
        after = (
            await read_balance(
                self._http,
                self.settings.api_url,
                key,
                self.gate,
                lambda: _policy_allows(admit),
                self.ledger,
            )
            if before is not None
            else None
        )
        reconciled = balance_delta(before, after) if before is not None else None
        if reconciled is None:
            return _failed(document, "unknown credit usage; reservation counts toward cap.")
        try:
            await self.ledger.finish(
                reservation,
                max(reservation.credits, reconciled),
                recovered=recovered,
                attributed=False,
            )
        except CreditLedgerError:
            return _failed(document, "credit accounting could not be finalized.")
        return _failed(document, "credit usage reconciled from team balance delta.")

    async def _finish(
        self,
        document: Document,
        reservation: CreditReservation,
        reported: int | None,
        recovered: bool | None,
    ) -> Document:
        try:
            await self.ledger.finish(reservation, reported, recovered=recovered)
        except CreditLedgerError:
            logger.warning("Firecrawl credit accounting could not be finalized")
            return _failed(document, "credit accounting could not be finalized.")
        return document

    async def _request(
        self,
        url: str,
        key: SecretStr,
        timeout_s: float,
        admit: Callable[[], Awaitable[bool]] | None,
        sending: Callable[[CreditReservation, bool | None], None],
        reservation: CreditReservation,
    ) -> tuple[int, bytes]:
        manager = (
            network_slot(self.gate, self.settings.api_url)
            if self.gate is not None
            else nullcontext(None)
        )
        async with manager as lease:
            if (lease and not lease.admission.allowed) or not await _policy_allows(admit):
                raise _PolicyRefused()
            async with AsyncExitStack() as stack:
                budget = current_budget.get()
                with budget.queued() if budget else nullcontext():
                    dispatch = await stack.enter_async_context(self.ledger.dispatch(reservation))
                return await self._send(url, key, timeout_s, admit, sending, dispatch, lease)

    async def _send(
        self,
        url: str,
        key: SecretStr,
        timeout_s: float,
        admit: Callable[[], Awaitable[bool]] | None,
        sending: Callable[[CreditReservation, bool | None], None],
        dispatch: CreditDispatch,
        lease: DispatchLease | None,
    ) -> tuple[int, bytes]:
        async def authorize() -> CreditReservation:
            if not await _policy_allows(admit):
                raise _PolicyRefused()
            updated = await dispatch.authorize(self.settings.monthly_credit_cap)
            if updated is None:
                raise _CreditRefused()
            sending(updated, False)
            return updated

        async def acknowledge() -> None:
            await dispatch.started()
            if lease:
                await lease.acknowledge()

        traced = False
        writing_https_post = False
        authorized = await authorize()

        async def trace(event: str, info: dict[str, object]) -> None:
            nonlocal traced, authorized, writing_https_post
            traced = True
            if event in {
                "http11.send_request_headers.started",
                "http2.send_request_headers.started",
            }:
                # A slow connection can cross UTC month or outlive another call's billing.
                authorized = await authorize()
                sending(authorized, None)  # A partial write can cost credits.
            elif event in {
                "http11.send_request_headers.complete",
                "http2.send_request_headers.complete",
            }:
                sending(authorized, True)
                await acknowledge()
            elif event in {"http11.send_request_body.started", "http2.send_request_body.started"}:
                request = info.get("request")
                writing_https_post = (
                    getattr(request, "method", None) == b"POST"
                    and getattr(getattr(request, "url", None), "scheme", None) == b"https"
                )
            elif writing_https_post and event in {
                "http11.send_request_body.complete",
                "http2.send_request_body.complete",
            }:
                # A tunneled HTTPS POST was written to the origin. CONNECT and the local
                # HTTP relay use separate requests; pacing still waits for the response.
                sending(authorized, True)

        try:
            async with self._http.stream(
                "POST",
                self.settings.api_url,
                json={
                    "url": url,
                    "formats": ["markdown"],
                    "onlyMainContent": True,
                    "storeInCache": False,
                    # The reservation covers one credit a page. Text extraction only: the
                    # default parser turned a report's charts into tables of guessed values.
                    "parsers": [
                        {"type": "pdf", "mode": "fast", "maxPages": authorized.credits},
                        "image",
                    ],
                },
                headers={
                    "Authorization": "Bearer " + key.get_secret_value(),
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                follow_redirects=False,
                timeout=timeout_s,
                extensions={"trace": trace},
            ) as response:
                sending(authorized, True)
                await acknowledge()  # Custom transports may not emit HTTPX trace events.
                self._check_peer(response)
                await self.ledger.defer(response.headers.get("retry-after"))
                return response.status_code, await _read_response(response)
        except BaseException:
            if not traced:
                # Potential charge, but an opaque failure provides no evidence of dispatch.
                sending(authorized, None)
            raise

    def _check_peer(self, response: httpx.Response) -> None:
        if self.gate is None:
            return
        try:
            check_response_peer(self.gate, response)
        except PermissionError as exc:
            raise _PeerRefused() from exc

    async def close(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> FirecrawlClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()
