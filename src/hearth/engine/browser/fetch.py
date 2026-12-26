"""Admit Chrome requests before each hop and capture downloads in Chrome's network stack."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit

from playwright.async_api import CDPSession, Error, Page, Route, WebSocketRoute
from pydantic import BaseModel, Field

from hearth.cleanup import finish_cleanup
from hearth.egress.bridge import ProxyBridge
from hearth.egress.browser import BrowserRouting
from hearth.egress.browser_errors import browser_error_label
from hearth.egress.errors import EgressUnavailable, OriginRefused
from hearth.engine.browser.ad_hosts import AdBlock
from hearth.engine.browser.attachments import PendingAttachments
from hearth.engine.browser.cdp_targets import Session, TargetGuard
from hearth.engine.browser.driver import _bounded_close
from hearth.engine.browser.late_text import OwnData, PageActivity
from hearth.engine.browser.main_response import MainResponses, take_main_response
from hearth.engine.detect.verdict import detect
from hearth.engine.direct.arrival import Arrival, arrival, cut_in_time
from hearth.engine.direct.client import (
    PDF_CAP,
    TEXT_CAP,
    BodyTooLarge,
    DataFile,
    RawResource,
    content_kind,
    data_file,
    size_cap,
)
from hearth.engine.direct.second_connection import SecondConnection
from hearth.engine.direct.unfinished import (
    Cut,
    Piece,
    sent_whole,
    unfinished_files,
)
from hearth.engine.snapshot.direct_line import lost, open_session, reaches
from hearth.engine.table.archive import size_text
from hearth.models import BlockInfo, Document
from hearth.policy.gate import PolicyGate
from hearth.policy.throttle import asks_to_wait
from hearth.ports import Admission, DispatchLease, Gatekeeper
from hearth.reading.request_budget import RequestBudget, network_slot
from hearth.reading.request_feedback import RequestFeedback
from hearth.reading.timing import Download, Gathered
from hearth.request_context import PUBLIC_REFUSALS, feed_cap, original_redirect, text_only
from hearth.text.links import clean_url

log = logging.getLogger(__name__)


def _refused_response(status: int, headers: Mapping[str, str]) -> bool:
    return (
        status in PUBLIC_REFUSALS
        or headers.get("cf-mitigated", "").lower() == "challenge"
        or asks_to_wait(status, headers.get("retry-after"), headers)
    )


class BrowserRefused(PermissionError):
    """Chrome inside hearth stopped the main document itself; no network fault, no policy."""


def _too_large(cap: int, size: int | None) -> BodyTooLarge:
    found = f": the file is {size_text(size)} ({size:,} bytes)" if size is not None else ""
    return BodyTooLarge(f"Browser response exceeds size cap of {cap} bytes{found}")


async def _detach_session(session: CDPSession) -> None:
    try:
        await _bounded_close(session.detach(), "browser session")
    except Error as error:
        label = browser_error_label(error)
        log.debug("Fetch session already detached: %s", label)


class _Request(BaseModel):
    url: str
    method: str = ""
    headers: dict[str, str] = Field(default_factory=dict)


class _Header(BaseModel):
    name: str
    value: str


@dataclass(frozen=True)
class _ClientHints:
    network_id: str
    names: frozenset[str]


# Playwright pauses every request in any case, to sign in to hearth's proxy. With no route at all it
# loses one that Chrome sends again with client hints, and the page never loads (2026-12-24).
_NO_ADDRESS = re.compile(r"(?!)")


class _Paused(BaseModel):
    requestId: str
    request: _Request
    resourceType: str
    frameId: str
    responseStatusCode: int | None = None
    responseErrorReason: str | None = None
    responseHeaders: tuple[_Header, ...] = ()
    networkId: str | None = None
    redirectedRequestId: str | None = None

    def client_hints(self) -> _ClientHints | None:
        if (
            not self.networkId
            or self.request.method != "GET"
            or not self.request.url.startswith("https://")
        ):
            return None
        names = frozenset(
            k.lower() for k in self.request.headers if k.lower().startswith("sec-ch-")
        )
        return _ClientHints(self.networkId, names)


class BrowserFetch:
    _own_data_at: float | None = None  # when the page's own site last answered a data request
    # For a PDF that does not arrive in time (engine/direct/unfinished.py): the part of one this
    # navigation asks for, and how long before the deadline a download must be whole.
    piece: Piece | None = None
    download_latest_s = 0.0

    def __init__(  # noqa: PLR0913 - keyword-only collaborators of one page read
        self,
        page: Page,
        gate: Gatekeeper,
        url: str,
        *,
        budget: RequestBudget | None = None,
        proxy: ProxyBridge | None = None,
        abort: Callable[[], Awaitable[bool]] | None = None,
        attachments: PendingAttachments | None = None,
        prefetched: RawResource | None = None,
        ad_hosts: frozenset[str] = frozenset(),
        release_turn: Callable[[], None] | None = None,
    ) -> None:
        self.page = page
        # Listed ad and tracker hosts are refused before admission (ad_hosts.txt).
        self.ad_block = AdBlock(ad_hosts, url)
        self.gate = gate
        self._routing = BrowserRouting(gate, proxy)
        self.url = url
        self._navigation_url = url
        self._document_requests = 0
        self._budget = budget
        self._abort = abort
        self._attachments = attachments if attachments is not None else PendingAttachments()
        self._prefetched = prefetched
        self._release_turn = release_turn
        self._original_redirect = original_redirect.get()
        self._feed_cap = feed_cap.get()
        self._text_only = text_only.get()
        # Set before the page's items are clicked, which a page with a socket rules out.
        self.reads_only = False  # (open_items.py)
        self.socket_opened = False
        self._next_original = urldefrag(url).url
        self._original_hops: set[str] = set()
        self._site_active = False
        self.rendered_prefetch = False
        self._lease: AbstractAsyncContextManager[DispatchLease] | None = None
        self._main_admission = asyncio.Lock()
        self._dispatch: DispatchLease | None = None
        self._unanswered: DispatchLease | None = None  # Until the response headers arrive.
        self._dispatch_network_id: str | None = None
        self._pending_hints: _ClientHints | None = None
        self._main_request_id: str | None = None
        self._prefetched_request_id: str | None = None
        self._feedback: RequestFeedback | None = None
        self._observed = False
        self._navigation_s: float | None = None
        self.session: CDPSession | None = None
        self._browser_session: CDPSession | None = None
        self.raw: RawResource | None = None
        self.downloading: Download | None = None  # a PDF Chrome is still receiving
        self.unfinished = unfinished_files.get()
        self._failure: Exception | None = None
        self.connected_ip_version: Literal[4, 6] | None = None
        self._upgraded_to = ""  # Chrome's own http -> https upgrade of the main document
        self.response: tuple[int, dict[str, str]] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._main_frame = ""
        self._main_requests: set[str] = set()
        self._data_requests: dict[str, bool] = {}  # request id -> same origin
        self._data_finished_at: float | None = None
        self.activity = PageActivity()
        self._peer_spaces: dict[str, str] = {}
        self._peer_ready: dict[str, asyncio.Event] = {}
        self._targets = TargetGuard(self._schedule)

    @property
    def failure(self) -> Exception | None:
        if self._failure:
            return self._failure
        if gone := lost(self.page):
            return gone
        try:
            self._routing.check()
        except EgressUnavailable as exc:
            return exc
        return None

    @failure.setter
    def failure(self, value: Exception | None) -> None:
        self._failure = value

    @property
    def closed_child_targets(self) -> int:
        return self._targets.closed_child_targets

    async def __aenter__(self) -> BrowserFetch:
        try:
            await self._setup()
        except BaseException:
            await finish_cleanup(self._cleanup())
            raise
        return self

    async def _setup(self) -> None:
        # Context routing also covers a pop-up's requests. The direct line closes pop-ups before
        # they start, and this second check of every request would only delay everything else.
        checked = _NO_ADDRESS if reaches(self.page) else "**/*"
        await self.page.context.route(checked, self._admit)
        await self.page.context.route_web_socket("**/*", self._websocket)
        self.session = await open_session(self.page)
        frame_tree = await self.session.send("Page.getFrameTree")
        self._main_frame = frame_tree["frameTree"]["frame"]["id"]
        browser = self.page.context.browser
        assert browser is not None
        # Chrome can attach before Playwright delivers the handle. Keep that reply alive
        # across caller cancellation so the browser-wide session can still be detached.
        opening = asyncio.create_task(browser.new_browser_cdp_session())
        try:
            self._browser_session = await asyncio.shield(opening)
        except asyncio.CancelledError:
            await finish_cleanup(self._attachments.discard(opening))
            raise
        info = await self.session.send("Target.getTargetInfo")
        await self._targets.block_shared_workers(
            self._browser_session, info["targetInfo"]["browserContextId"]
        )
        self.session.on("Network.responseReceived", self._response_received)
        self.session.on("Network.requestWillBeSent", self._request_sent)
        self.session.on("Network.loadingFinished", self._data_finished)
        self.session.on("Network.loadingFailed", self._data_finished)
        self.activity.watch(self.session, self._main_frame)
        if (take := take_main_response.get()) is not None and self._prefetched is None:
            MainResponses(
                self.session,
                self._main_frame,
                self.url,
                take,
                sound=lambda: self.failure is None and self.raw is None,
                observe=self.observe,
                tasks=self._tasks,
            )
        self.session.on("Network.requestWillBeSentExtraInfo", self._request_extra)
        self.session.on("Network.responseReceivedExtraInfo", self._response_extra)
        await self.session.send("Network.enable")
        self.session.on("Fetch.requestPaused", self._schedule)
        await self._targets.install(self.session)
        await self.session.send(
            "Fetch.enable",
            {
                "patterns": [
                    {"urlPattern": "*", "requestStage": "Request"},
                    {"urlPattern": "*", "resourceType": "Document", "requestStage": "Response"},
                ]
            },
        )

    async def __aexit__(self, *exc: object) -> None:
        self._site_done()
        if self._feedback and not self._observed and len(exc) > 1:
            self._feedback.failure(exc[1] if isinstance(exc[1], BaseException) else None)
        await finish_cleanup(self._cleanup())

    async def _cleanup(self) -> None:
        # Keep admission active until the throwaway context can no longer issue requests.
        try:
            closed = await _bounded_close(self.page.context.close(), "fetch context")
        except Error as error:
            label = browser_error_label(error)
            log.debug("Fetch context close failed: %s", label)
            closed = False
        if not closed:
            closed = self._abort is not None and await self._abort()
        if not closed:
            log.error("Browser cleanup unverified; host admission remains held")
            return
        async with AsyncExitStack() as cleanup:
            for session in (self._browser_session, self.session):
                if session is not None:
                    cleanup.push_async_callback(_detach_session, session)
            cleanup.push_async_callback(self._release_main)
            cleanup.push_async_callback(self._stop_tasks)
            await _bounded_close(self._targets.close(), "browser targets")

    async def _stop_tasks(self) -> None:
        if self._tasks:
            tasks = tuple(self._tasks)
            for task in tasks:
                task.cancel()
            await _bounded_close(self._join_tasks(tasks), "browser request tasks")

    async def _join_tasks(self, tasks: tuple[asyncio.Task[None], ...]) -> None:
        await asyncio.gather(*tasks, return_exceptions=True)

    def _check_address(self, response: dict[str, Any]) -> Literal[4, 6] | None:
        address = response.get("remoteIPAddress")
        if not address:
            return None
        # Chrome reports bracketed IPv6; gates receive an address without transport decoration.
        address = address.split("%", 1)[0].strip("[]")
        try:
            self._routing.check_peer(address, response.get("remotePort"))
        except (PermissionError, EgressUnavailable) as exc:
            self.failure = exc
            self.raw = None
            return None
        if proxy := self._routing.proxy:
            url = response.get("url", "")
            return (
                proxy.forwarded_ip_version(url) if url.startswith(("http://", "https://")) else None
            )
        return 6 if ":" in address else 4

    def _response_received(self, event: dict[str, Any]) -> None:
        if event.get("frameId") == self._main_frame:
            version = self._check_address(event["response"])
            if event.get("type") == "Document":
                self.connected_ip_version = version

    def _request_sent(self, event: dict[str, Any]) -> None:
        if event.get("frameId") == self._main_frame:
            identifier = event["requestId"]
            self._main_requests.add(identifier)
            request = event.get("request", {})
            # A redirect can reuse the request ID for a different origin.
            self._data_requests.pop(identifier, None)
            # The page's own data GET, to its origin or an API host: while the page shows an empty
            # result it is provisional (settle.py). Admission follows; a request hearth refuses is
            # withdrawn at once (`_withdraw`), so only what policy admitted is waited for.
            if event.get("type") in {"XHR", "Fetch"} and request.get("method") == "GET":
                self._data_requests[identifier] = (
                    urlsplit(request.get("url", ""))[:2]
                    == urlsplit(event.get("documentURL", self.url))[:2]
                )
            if "redirectResponse" in event:
                redirect = event["redirectResponse"]
                reason = {k.lower(): v for k, v in redirect.get("headers", {}).items()}.get(
                    "non-authoritative-reason"
                )
                if event.get("type") == "Document" and reason == "HttpsUpgrades":
                    self._upgraded_to = request.get("url", "")
                version = self._check_address(redirect)
                if event.get("type") == "Document":
                    self.connected_ip_version = version
                self._peer_spaces.pop(identifier, None)
                self._peer_ready.pop(identifier, None)

    def _withdraw(self, network_id: str | None) -> None:
        """A request hearth refused will never answer: the page is not waiting for its data."""
        if network_id is not None:
            self._data_requests.pop(network_id, None)

    def _data_finished(self, event: dict[str, Any]) -> None:
        if event["requestId"] in self._data_requests:
            own = self._data_requests.pop(event["requestId"])
            self._data_finished_at = time.monotonic()
            if own:
                self._own_data_at = self._data_finished_at

    def only_external_data(self) -> bool:
        """An outstanding third-party request could be unrelated to the empty result."""
        return bool(self._data_requests) and not any(self._data_requests.values())

    def own_data(self, since: float) -> OwnData:
        """The page's requests to its own site for data: one open, or one answered since then."""
        if any(self._data_requests.values()):
            return "open"
        came = self._own_data_at is not None and self._own_data_at >= since
        return "came" if came else "none"

    def data_pending(self) -> bool:
        # A completed response may still be in the page's render callback.
        return bool(self._data_requests) or (
            self._data_finished_at is not None and time.monotonic() - self._data_finished_at < 0.6
        )

    def _response_extra(self, event: dict[str, Any]) -> None:
        identifier = event["requestId"]
        if identifier in self._main_requests:
            self._peer_spaces[identifier] = event.get("resourceIPAddressSpace", "Unknown")
            self._peer_ready.setdefault(identifier, asyncio.Event()).set()

    def _request_extra(self, event: dict[str, Any]) -> None:
        if self._pending_hints and event["requestId"] == self._pending_hints.network_id:
            self._pending_hints = None  # Chrome has already sent this request.
        if self._routing.proxy:
            return  # Relay handoff precedes upstream setup; pace from the origin response.
        if self._dispatch is not None and event["requestId"] == self._dispatch_network_id:
            dispatch, self._dispatch = self._dispatch, None
            task = asyncio.create_task(dispatch.acknowledge())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _acknowledge_dispatch(self) -> None:
        self._pending_hints = None
        dispatch, self._dispatch = self._dispatch, None
        if dispatch is not None:
            await dispatch.acknowledge()

    async def _acknowledge_response(self, paused: _Paused) -> None:
        # ExtraInfo is optional; a response proves handoff even when that event is absent.
        status = paused.responseStatusCode
        if status is None or not self._is_main_document(paused):
            return
        # Keep a server's cooldown even if a replacement navigation will supply the output.
        url = paused.request.url
        if (
            self._feedback
            and paused.requestId != self._prefetched_request_id
            and url.startswith(("http://", "https://"))
        ):
            self._feedback.headers(
                status,
                {h.name.lower(): h.value for h in paused.responseHeaders},
                responding_url=url,
            )
        if self._is_main_response(paused):
            if self._unanswered is not None:
                self._unanswered.answered()
                self._unanswered = None
            await self._acknowledge_dispatch()

    async def _check_download_peer(self, identifier: str | None, url: str) -> None:
        if self._routing.proxy:
            self._routing.check_download_peer(url)
            return
        # Intercepted streams never emit responseReceived; ExtraInfo records the connected space.
        if identifier and identifier not in self._peer_spaces:
            try:
                async with asyncio.timeout(1):
                    await self._peer_ready.setdefault(identifier, asyncio.Event()).wait()
            except TimeoutError:
                log.debug("Chrome did not report the download peer address space")
        space = self._peer_spaces.get(identifier or "", "Unknown")
        category_address = {"Loopback": "127.0.0.1", "Local": "10.0.0.1", "Unknown": "::"}
        if space != "Public" and not self.gate.address_allowed(category_address.get(space, "::")):
            raise PermissionError(f"private_address: connected download address space is {space}")

    async def _websocket(self, route: WebSocketRoute) -> None:
        if self._original_redirect is not None:
            await route.close(code=1008, reason="Original-public read")
            return
        if self.reads_only:
            await route.close(code=1008, reason="The page may only read")
            return
        self.socket_opened = True
        parts = urlsplit(route.url)
        if self.ad_block.refuses(route.url, main_document=False):
            await route.close(code=1008, reason="Ad or tracker host refused by the reader")
            return
        try:
            admission = await self._routing.admit(
                urlunsplit(parts._replace(scheme="https" if parts.scheme == "wss" else "http"))
            )
        except EgressUnavailable as exc:
            self.failure = exc
            await route.close(code=1008, reason="Required egress route unavailable")
            return
        if admission.allowed:
            route.connect_to_server()
        else:
            await route.close(code=1008, reason="Connection denied by reader policy")

    async def _admit(self, route: Route) -> None:
        try:
            guarded = self.reads_only or self._original_redirect is not None
            if guarded and route.request.method not in {"GET", "HEAD"}:
                await route.abort("blockedbyclient")
                return
            if route.request.is_navigation_request() and route.request.frame.page != self.page:
                await route.abort("blockedbyclient")
                return
            main = (
                route.request.is_navigation_request()
                and route.request.frame == self.page.main_frame
            )
            if self.ad_block.refuses(route.request.url, main_document=main):
                await route.abort("blockedbyclient")
                return
            admission = await self._routing.admit(route.request.url)
            if admission.allowed:
                await route.continue_()
            else:
                if (
                    route.request.is_navigation_request()
                    and route.request.frame == self.page.main_frame
                ):
                    self.failure = PermissionError(admission.reason or "Browser request denied")
                await route.abort("blockedbyclient")
        except EgressUnavailable as exc:
            self.failure = exc
            await route.abort("blockedbyclient")
        except (Error, OSError, ValueError) as exc:
            label = browser_error_label(exc)
            log.debug("Browser context request failed (%s)", label)
            await route.abort("blockedbyclient")

    def _schedule(self, event: dict[str, Any], session: Session | None = None) -> None:
        active = session or self.session
        assert active is not None
        task = asyncio.create_task(self._handle(event, active))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle(self, event: dict[str, Any], session: Session) -> None:
        # Playwright dispatches events in its own context, not necessarily the scrape's task.
        with self._routing.request_scope():
            await self._handle_scoped(event, session)

    async def _release_main(self) -> None:
        self._pending_hints = None
        self._site_done()
        self._dispatch = self._unanswered = None
        self._main_request_id = None
        lease, self._lease = self._lease, None
        if lease is not None:
            await lease.__aexit__(None, None, None)

    async def _resume_hint_restart(
        self, paused: _Paused, hints: _ClientHints | None
    ) -> Admission | None:
        # TLS ACCEPT_CH can restart an unsent GET with additional hints and a new Fetch ID.
        # An HTTP Critical-CH response, by contrast, has already acknowledged the dispatch.
        pending = self._pending_hints
        if (
            pending is None
            or hints is None
            or hints.network_id != pending.network_id
            or not hints.names > pending.names
            or paused.request.url != self._navigation_url
            or paused.redirectedRequestId is not None
        ):
            return None
        admission = await self._routing.admit(paused.request.url)
        if not admission.allowed:
            return admission
        # A send or response can arrive during the policy check. A sibling can also
        # have established a cooldown; then let normal admission wait or report it.
        if self._pending_hints is not pending or (
            isinstance(self.gate, PolicyGate)
            and self.gate.cooldown_past(paused.request.url, asyncio.get_running_loop().time())
        ):
            return None
        self._pending_hints = None
        self._main_request_id = paused.requestId
        return admission

    async def _admit_request(self, paused: _Paused) -> Admission:
        if paused.resourceType != "Document" or paused.frameId != self._main_frame:
            return await self.gate.allows(paused.request.url)
        # A page can start a second main-frame navigation while the first is still being
        # admitted (meta refresh plus script redirect). Releasing the previous lease, entering
        # the new one and recording it are one step, so every lease is released explicitly and
        # a replaced navigation's unacknowledged dispatch cannot hold the host for the next.
        async with self._main_admission:
            hints = paused.client_hints()
            if admission := await self._resume_hint_restart(paused, hints):
                return admission
            # Release the prior hop before waiting, including same-host and opposing redirects.
            await self._release_main()
            lease = network_slot(self.gate, paused.request.url, budget=self._budget)
            dispatch = await lease.__aenter__()
            self._lease = lease
            admission = dispatch.admission
            if self._release_turn is not None:
                self._release_turn()
                self._release_turn = None
            if admission.allowed:
                if self._budget is not None:
                    self._budget.timing.site.start()
                    self._site_active = True
                self._document_requests += 1
                self._navigation_url = paused.request.url
                self._main_request_id = paused.requestId
                self._pending_hints = hints
                self.response = None
                self._dispatch = self._unanswered = dispatch
                dispatch.expect_reply()
                # Redirects reuse Network IDs and timing; response-stage acknowledgment is
                # unambiguous.
                self._dispatch_network_id = (
                    paused.networkId if paused.redirectedRequestId is None else None
                )
                self._feedback = RequestFeedback(self.gate, paused.request.url, self._budget)
                self._observed = False
                self._navigation_s = None
        return admission

    def navigation_done(self) -> None:
        self._site_done()
        if self._feedback:
            self._navigation_s = time.monotonic() - self._feedback.started

    def _site_done(self) -> None:
        if self._budget is not None and self._site_active:
            self._budget.timing.site.stop()
            self._site_active = False

    def connection_refusal(
        self, error: Error | None = None
    ) -> OriginRefused | EgressUnavailable | PermissionError | None:
        proxy = self._routing.proxy
        if proxy:
            return proxy.refusal(self._navigation_url)
        message = str(error).split("\n", 1)[0]
        if "net::ERR_CONNECTION_RESET" in message:
            return OriginRefused("reset")
        if "net::ERR_CONNECTION_REFUSED" in message:
            return OriginRefused("refused")
        return None

    def client_block(self, error: Error) -> BrowserRefused | None:
        """Chrome refused the navigation itself. hearth's own refusals set `failure` instead."""
        if "net::ERR_BLOCKED_BY_CLIENT" not in str(error).split("\n", 1)[0]:
            return None
        if self._upgraded_to:
            where = f" after it upgraded the http address to {self._upgraded_to}"
        elif self._navigation_url != self.url:
            where = f" at {self._navigation_url}, where the page had redirected"
        else:
            where = ""
        return BrowserRefused(
            "browser_refused: Chrome inside hearth stopped the read itself "
            f"(net::ERR_BLOCKED_BY_CLIENT){where}; no hearth policy refused it and it is not "
            "a network fault"
        )

    def observe(self, document: Document) -> None:
        if self._feedback and not self._observed:
            self._feedback.record(
                document.status,
                document.http_status,
                latency_s=self._navigation_s,
            )
            self._observed = True

    def ran_out_of_time(self) -> None:
        """A page read as it stood at its deadline paces its host as a timeout would."""
        if self._feedback and not self._observed:
            self._feedback.record("timeout")
            self._observed = True

    async def _check_redirect(self, paused: _Paused) -> None:
        if self._is_main_response(paused) and self._feedback:
            self._feedback.record("ok", paused.responseStatusCode)
            self._observed = True
        location = next(
            (h.value for h in paused.responseHeaders if h.name.lower() == "location"), None
        )
        if location:
            destination = urljoin(paused.request.url, location)
            if self._original_redirect is not None and self._is_main_response(paused):
                clean = urldefrag(clean_url(destination) or destination).url
                if (
                    clean in self._original_hops
                    or len(self._original_hops) >= 3
                    or not self._original_redirect(destination)
                ):
                    raise PermissionError("Redirect left the supported original public page")
                self._next_original = clean
            admission = await self.gate.allows(destination)
            if not admission.allowed:
                reason = admission.reason or "Browser redirect denied"
                raise PermissionError(f"{reason}: the page redirected to {destination}")

    async def _serve_prefetch(self, paused: _Paused, session: Session) -> bool:
        # Only the first navigation can consume the response obtained in this scrape.
        if not (
            session is self.session
            and paused.responseStatusCode is None
            and paused.resourceType == "Document"
            and paused.frameId == self._main_frame
        ):
            return False
        raw, self._prefetched = self._prefetched, None
        self.rendered_prefetch = False
        if (
            raw is None
            or not raw.render_reusable
            or paused.request.method != "GET"
            or not (paused.request.url == raw.final_url == raw.url == self.url)
        ):
            return False
        admission = await self._routing.admit(paused.request.url)
        if not admission.allowed:
            raise PermissionError(admission.reason or "Browser navigation denied")
        # The body is already decoded. Keep content type, CSP and the other origin policies.
        omit = {
            "connection",
            "content-encoding",
            "content-length",
            "keep-alive",
            "proxy-authenticate",
            "proxy-authorization",
            "set-cookie",
            "te",
            "trailer",
            "transfer-encoding",
            "upgrade",
        }
        headers = {key: value for key, value in raw.headers.items() if key not in omit}
        self._prefetched_request_id = paused.requestId
        await session.send(
            "Fetch.fulfillRequest",
            {
                "requestId": paused.requestId,
                "responseCode": raw.status,
                "responseHeaders": [{"name": k, "value": v} for k, v in headers.items()],
                "body": base64.b64encode(raw.body).decode("ascii"),
            },
        )
        self.response = (raw.status, headers)
        self.rendered_prefetch = True
        return True

    def _is_main_document(self, paused: _Paused) -> bool:
        return paused.resourceType == "Document" and paused.frameId == self._main_frame

    def _is_main_response(self, paused: _Paused) -> bool:
        # Reloads can have the same URL. Fetch identifies each admitted hop separately.
        return self._is_main_document(paused) and paused.requestId == self._main_request_id

    async def _stop_original(self, paused: _Paused, session: Session) -> bool:
        if self._original_redirect is None:
            return False
        status = paused.responseStatusCode
        main = self._is_main_document(paused)
        if status is None:
            if paused.request.method in {"GET", "HEAD"} and self.raw is None:
                if not main:
                    return False
                url = urldefrag(clean_url(paused.request.url) or paused.request.url).url
                if self._next_original and url == self._next_original:
                    self._original_hops.add(url)
                    self._next_original = ""
                    return False
        elif self._is_main_response(paused):
            headers = {h.name.lower(): h.value for h in paused.responseHeaders}
            if not _refused_response(status, headers):
                return False
            # Do not give a refusal's scripts a chance to run. Preserve its HTTP evidence.
            self.raw = RawResource(
                self.url, paused.request.url, status, headers, b"", datetime.now(UTC)
            )
        else:
            return False
        await session.send(
            "Fetch.failRequest", {"requestId": paused.requestId, "errorReason": "Aborted"}
        )
        return True

    def original_refusal(self) -> Document | None:
        raw = self.raw
        if (
            self._original_redirect is None
            or raw is None
            or not _refused_response(raw.status, raw.headers)
        ):
            return None
        # The browser saw the publisher's final status before aborting. The generic
        # byte reader treats some statuses as provisional and expects to render HTML.
        verdict = detect(raw.status, raw.headers, raw.final_url, "", "", "", 0)
        recognized = verdict.status in {"blocked", "login_wall", "consent_wall"}
        return Document(
            url=raw.url,
            final_url=raw.final_url,
            status=verdict.status if recognized else "blocked",
            http_status=raw.status,
            block=verdict.block
            if recognized
            else BlockInfo(
                kind=f"http_{raw.status}" if raw.status in PUBLIC_REFUSALS else "rate_limited",
                evidence=f"HTTP {raw.status}",
                suggestion="Respect the publisher's refusal.",
            ),
            fetched_at=raw.fetched_at,
        )

    def _brings_no_text(self, kind: str) -> bool:
        """A picture, font or recording of an archived copy, each one more slow archive answer."""
        return self._text_only and kind in {"Image", "Media", "Font"}

    async def _handle_scoped(  # noqa: PLR0912 - request/response dispatch in wire order
        self, event: dict[str, Any], session: Session
    ) -> None:
        paused = _Paused.model_validate(event)
        try:
            await self._acknowledge_response(paused)
            if self.failure is not None:
                raise self.failure
            if paused.responseErrorReason is not None and self._is_main_document(paused):
                # CDP also pauses at the response stage when no HTTP status was received.
                if self._is_main_response(paused):
                    self._pending_hints = None
                await session.send("Fetch.continueRequest", {"requestId": paused.requestId})
                return
            if await self._stop_original(paused, session):
                return
            if await self._serve_prefetch(paused, session):
                return
            if paused.responseStatusCode and 300 <= paused.responseStatusCode < 400:
                await self._check_redirect(paused)
            if paused.responseStatusCode is None:
                main = paused.resourceType == "Document" and paused.frameId == self._main_frame
                # Asked here too: with a direct line `_admit` sees no request at all.
                sends = self.reads_only and paused.request.method not in {"GET", "HEAD"}
                if (
                    sends
                    or self._brings_no_text(paused.resourceType)
                    or self.ad_block.refuses(paused.request.url, main_document=main)
                ):
                    self._withdraw(paused.networkId)
                    await session.send(
                        "Fetch.failRequest",
                        {"requestId": paused.requestId, "errorReason": "BlockedByClient"},
                    )
                    return
                if paused.request.url.startswith(("http://", "https://")):
                    admission = await self._admit_request(paused)
                    if not admission.allowed:
                        raise PermissionError(
                            admission.reason or "Browser request denied by policy"
                        )
                elif paused.request.url.startswith(("file:", "ftp:")):
                    raise PermissionError("Browser request scheme denied")
            elif self._is_main_response(paused) and not 300 <= paused.responseStatusCode < 400:
                headers = {h.name.lower(): h.value for h in paused.responseHeaders}
                proxy = self._routing.proxy
                if (
                    paused.responseStatusCode == 502
                    and proxy
                    and not proxy.was_forwarded(paused.request.url)
                    and (refusal := proxy.refusal(paused.request.url))
                ):
                    raise refusal
                self.response = (paused.responseStatusCode, headers)
                kind = content_kind(b"", headers.get("content-type", "text/html"))
                if (
                    kind != "html"
                    or headers.get("content-length") == "0"
                    or "attachment" in headers.get("content-disposition", "").lower()
                ):
                    await self._download(paused, headers)
                    return
            await session.send("Fetch.continueRequest", self._going_on(paused))
        except (Error, OSError, ValueError) as exc:
            label = browser_error_label(exc)
            log.debug("Chrome request failed: %s", label)
            # A denied subresource is withheld; only a document failure stops extraction.
            self._withdraw(paused.networkId)
            if paused.resourceType == "Document" and paused.frameId == self._main_frame:
                self.failure = exc
            try:
                await session.send(
                    "Fetch.failRequest",
                    {"requestId": paused.requestId, "errorReason": "BlockedByClient"},
                )
            except Error as error:
                label = browser_error_label(error)
                log.debug("Request already ended: %s", label)

    def ask_for(self, piece: Piece | None) -> None:
        """What the next navigation of this tab is to bring; an earlier answer is let go."""
        self.piece, self.raw, self.response = piece, None, None

    def _going_on(self, paused: _Paused) -> dict[str, Any]:
        """The request as Chrome made it, plus the part of a file it is to ask for."""
        plain = {"requestId": paused.requestId}
        if (
            self.piece is None
            or paused.responseStatusCode is not None
            or not self._is_main_response(paused)
        ):
            return plain
        headers = {**paused.request.headers, **self.piece.headers()}
        return {**plain, "headers": [{"name": k, "value": v} for k, v in headers.items()]}

    def _watched(self, status: int, headers: Mapping[str, str]) -> Arrival | None:
        if self.unfinished is None:
            return None
        return arrival(status, headers, self._budget, self.download_latest_s)

    async def _read_stream(
        self,
        handle: str,
        body: Gathered,
        cap: int,
        size: int | None,
        watched: Arrival | None,
        url: str,
    ) -> None:
        """The response as Chrome receives it, into `body`."""
        assert self.session is not None and self.response is not None
        pdf = watched is not None and watched.before > 0  # A part: only of PDFs is one asked for.
        second = SecondConnection(self.gate, url, self.response[1], watched) if watched else None
        async with cut_in_time(watched, body, second) as came:
            while True:
                chunk = await self.session.send("IO.read", {"handle": handle, "size": 65536})
                data = (
                    base64.b64decode(chunk["data"])
                    if chunk.get("base64Encoded")
                    else chunk["data"].encode()
                )
                if not body and (pdf or data.lstrip().startswith(b"%PDF-")):
                    cap = PDF_CAP
                if len(body) + len(data) > cap:
                    raise _too_large(cap, size)
                if not body and (pdf or data.startswith(b"%PDF-")):
                    pdf = True
                    self.downloading = (
                        watched.download(body)
                        if watched
                        else Download(body, size, time.monotonic())
                    )
                body.extend(data)
                if chunk["eof"]:
                    return
                if pdf:
                    came()

    async def _download(self, event: _Paused, headers: dict[str, str]) -> None:
        assert self.session is not None
        await self._check_download_peer(event.networkId, event.request.url)
        result = await self.session.send(
            "Fetch.takeResponseBodyAsStream", {"requestId": event.requestId}
        )
        handle = result["stream"]
        body = Gathered()
        status, missing, begun = event.responseStatusCode or 200, None, b""
        kind = content_kind(b"", headers.get("content-type", ""))
        cap = size_cap(
            headers.get("content-type", ""),
            event.request.url,
            headers.get("content-disposition", ""),
        )
        if kind == "json" and self._feed_cap:
            cap = self._feed_cap  # a named feed (request_context.larger_feed)
        declared = headers.get("content-length", "")
        size = int(declared) if declared.isdecimal() else None
        # A body no cap here admits is not read at all, and its size is said: an 87.4 MB
        # workbook read 5 MiB and answered "check the network" (dol.gov, 2026-11-30).
        try:
            data = data_file(status, headers, event.request.url)
            if data and size is not None and size > TEXT_CAP:
                raise DataFile
            if size is not None and size > max(cap, PDF_CAP):
                raise _too_large(cap, size)
            try:
                if not (self.piece and sent_whole(self.piece.headers(), status)):
                    watched = self._watched(status, headers)
                    await self._read_stream(handle, body, cap, size, watched, event.request.url)
                self.downloading = None
            except BodyTooLarge as exc:
                if not data:
                    raise
                raise DataFile from exc
            except Cut as cut:
                begun = cut.body
                if self._budget is not None:
                    self._budget.timing.file = self.downloading
                if status == 200:  # A 206 says itself what it was to bring.
                    missing = cut.missing
            self.raw = RawResource(
                self.url,
                event.request.url,
                status,
                headers,
                begun or bytes(body),
                datetime.now(UTC),
                redirect_count=self._document_requests - 1,
                missing=missing,
            )
        finally:
            await self.session.send("IO.close", {"handle": handle})
        await self.session.send(
            "Fetch.failRequest", {"requestId": event.requestId, "errorReason": "Aborted"}
        )
