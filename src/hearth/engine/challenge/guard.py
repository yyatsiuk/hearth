"""Admission, pacing and response identity before attaching the DOM reader."""

import asyncio
from contextlib import AsyncExitStack
from typing import Any

from hearth.engine.browser.ad_hosts import AdBlock
from hearth.engine.challenge.browser import RecoveryBrowser
from hearth.policy.gate import PolicyGate
from hearth.policy.throttle import asks_to_wait
from hearth.ports import DispatchLease, Gatekeeper
from hearth.reading.request_budget import network_slot


class NetworkGuard:
    def __init__(
        self,
        browser: RecoveryBrowser,
        gate: Gatekeeper,
        proxy: dict[str, str],
        ad_hosts: frozenset[str] = frozenset(),
    ) -> None:
        self.browser, self.gate, self.proxy = browser, gate, proxy
        # Listed ad and tracker hosts are refused as in the ordinary reader (ad_hosts.txt).
        self.ad_block = AdBlock(ad_hosts)
        self.lease = AsyncExitStack()
        self.dispatch: DispatchLease | None = None
        self.lock = asyncio.Lock()
        self.tasks: set[asyncio.Task[None]] = set()
        self.failed = asyncio.Event()
        self._failure: BaseException | None = None
        self.response: tuple[int, dict[str, str]] | None = None
        self.response_url = ""
        self.rate_limited = False
        self.retry_after = ""
        self.main_frame = ""
        self.phase = "network_setup"
        self.main_statuses: list[int] = []
        self.settle_restarts = 0

    @property
    def failure(self) -> BaseException | None:
        return self._failure

    @failure.setter
    def failure(self, error: BaseException | None) -> None:
        self._failure = error
        if error is not None:
            self.failed.set()

    async def command(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self.browser.cdp.send(name, params, self.browser.session_id)
        except RuntimeError as error:
            # A replacement navigation can invalidate its paused predecessor before admission
            # or response continuation. That request has already ended; the new one drives the read.
            completions = {
                "Fetch.continueRequest",
                "Fetch.continueResponse",
                "Fetch.continueWithAuth",
                "Fetch.failRequest",
            }
            if name not in completions or str(error) != "Invalid InterceptionId.":
                raise
            return {}

    async def install(self) -> None:
        await self.browser.cdp.send("Browser.setDownloadBehavior", {"behavior": "deny"})
        await self.command("Page.enable", {})
        tree = await self.command("Page.getFrameTree", {})
        self.main_frame = tree["frameTree"]["frame"]["id"]
        await self.command(
            "Fetch.enable",
            {
                "handleAuthRequests": True,
                "patterns": [
                    {"urlPattern": "*", "requestStage": "Request"},
                    {"resourceType": "Document", "requestStage": "Response"},
                ],
            },
        )

    def _finished(self, task: asyncio.Task[None]) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and (error := task.exception()):
            self.failure = self.failure or error

    async def events(self) -> None:
        while True:
            event = await self.browser.cdp.events.get()
            if event.get("sessionId") != self.browser.session_id:
                continue
            if event.get("method") in {"Fetch.requestPaused", "Fetch.authRequired"}:
                task = asyncio.create_task(self.handle(event))
                self.tasks.add(task)
                task.add_done_callback(self._finished)

    async def handle(self, event: dict[str, Any]) -> None:
        params = event["params"]
        request_id = params["requestId"]
        if event["method"] == "Fetch.authRequired":
            response = {"response": "CancelAuth"}
            challenge = params["authChallenge"]
            if (
                challenge.get("source") == "Proxy"
                and challenge.get("origin", "").rstrip("/") == self.proxy["server"]
            ):
                response = {
                    "response": "ProvideCredentials",
                    "username": self.proxy["username"],
                    "password": self.proxy["password"],
                }
            await self.command(
                "Fetch.continueWithAuth",
                {
                    "requestId": request_id,
                    "authChallengeResponse": response,
                },
            )
            return
        if params.get("responseStatusCode") is not None:
            await self.response_headers(params)
            return
        url = params["request"]["url"]
        main = params.get("resourceType") == "Document" and params.get("frameId") == self.main_frame
        if self.ad_block.refuses(url, main_document=main):
            await self.command(
                "Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"}
            )
            return
        if main:
            async with self.lock:
                self.response = None
                self.response_url = ""
                await self.lease.aclose()
                self.lease = AsyncExitStack()
                self.dispatch = await self.lease.enter_async_context(network_slot(self.gate, url))
                admission = self.dispatch.admission
                self.dispatch.expect_reply()
        else:
            admission = await self.gate.allows(url)
        if admission.allowed and (not main or admission.retry_on_block):
            await self.command("Fetch.continueRequest", {"requestId": request_id})
        else:
            await self.command(
                "Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"}
            )
            if main:
                self.failure = PermissionError("Document refused by host policy")

    async def response_headers(self, event: dict[str, Any]) -> None:
        headers = list(event.get("responseHeaders", []))
        values = {h["name"].lower(): h["value"] for h in headers}
        status = event["responseStatusCode"]
        main = event.get("resourceType") == "Document" and event.get("frameId") == self.main_frame
        if main:
            self.rate_limited |= status == 429
            # Only the final main response asks for a wait: a redirect step's Retry-After is
            # spent before the page it leads to, and a 2xx asks for nothing (asks_to_wait).
            retry = values.get("retry-after")
            self.retry_after = (retry or "") if asks_to_wait(status, retry, values) else ""
            if self.dispatch is not None:
                self.dispatch.answered()
                await self.dispatch.acknowledge()
            self.response = status, values
            self.response_url = event["request"]["url"]
            self.main_statuses = [*self.main_statuses, status][-64:]
            if isinstance(self.gate, PolicyGate):
                self.gate.record_cooldown(
                    self.response_url, values.get("retry-after"), http_status=status
                )
        if main and status == 429:
            self.failure = RuntimeError("Observed HTTP 429")
            await self.browser.cdp.send("Target.closeTarget", {"targetId": self.browser.target_id})
            return
        headers.append(
            {
                "name": "Content-Security-Policy",
                "value": (
                    "sandbox allow-scripts allow-same-origin; frame-src 'none'; object-src 'none'"
                ),
            }
        )
        await self.command(
            "Fetch.continueResponse",
            {"requestId": event["requestId"], "responseCode": status, "responseHeaders": headers},
        )

    async def close(self) -> None:
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*tuple(self.tasks), return_exceptions=True)
        await self.lease.aclose()
