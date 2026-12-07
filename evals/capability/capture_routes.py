"""Check every browser route and pace top-level document loads per host."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from evals.capability.capture_documents import Documents
from evals.capability.network import Network, Reject
from playwright.async_api import BrowserContext, CDPSession, Error, WebSocketRoute


class Routes:
    def __init__(
        self,
        net: Network,
        browser: CDPSession,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.net = net
        self.browser = browser
        self.clock = clock
        self.sleep = sleep
        self.slots: dict[str, asyncio.Semaphore] = {}
        self.starts: dict[str, asyncio.Lock] = {}
        self.errors: list[Exception] = []
        self.documents = Documents(browser, self.errors)
        self.suppressed = 0

    async def install(self, context: BrowserContext) -> None:
        await context.route_web_socket("**/*", self.close_socket)
        await self.documents.install()
        # Context.route omits redirect hops. Chromium's browser-level Fetch sees every hop,
        # including a popup's first document before Playwright exposes its Page.
        self.browser.on("Fetch.requestPaused", self.handle)
        await self.browser.send("Fetch.enable", {"patterns": [{"requestStage": "Request"}]})

    async def close_socket(self, route: WebSocketRoute) -> None:
        self.suppressed += 1
        await route.close()

    async def handle(self, event: dict[str, Any]) -> None:
        request = event["request"]
        params = {"requestId": event["requestId"]}
        target = event.get("frameId", "")
        top = event["resourceType"] == "Document" and target in self.documents.pages
        try:
            host = self.net.rules.check(request["url"])
        except Reject as error:
            if top:
                self.errors.append(error)
            host = None
        network_id = event.get("networkId")
        if top and host and request["method"] in {"GET", "HEAD"} and not network_id:
            # Without a Network ID, no completion event can safely release this slot.
            self.errors.append(Error("Chromium omitted the top-level document's Network ID"))
            host = None
        try:
            if (
                host is None
                or request["method"] not in {"GET", "HEAD"}
                or event["resourceType"] in {"Media", "WebSocket"}
            ):
                self.suppressed += 1
                await self.browser.send(
                    "Fetch.failRequest", params | {"errorReason": "BlockedByClient"}
                )
                return
            resume = partial(self.browser.send, "Fetch.continueRequest", params)
            if top:
                key = (target, str(network_id))
                send = partial(self.documents.send, key, resume)
                await self.documents.track(key, partial(self.navigate, host, send))
            else:
                await resume()
        except Error as error:
            # A cancelled resource or closed popup no longer has a Fetch interception.
            if not str(error).endswith(": Invalid InterceptionId."):
                self.errors.append(error)

    async def navigate(
        self, host: str, resume: Callable[[], Awaitable[object]], finished: asyncio.Event
    ) -> None:
        if host not in self.slots:
            self.slots[host] = asyncio.Semaphore(self.net.rules.concurrency(host))
            self.starts[host] = asyncio.Lock()
        async with self.slots[host]:
            async with self.starts[host]:
                if finished.is_set():
                    return
                last = self.net.last.get(host)
                if last is not None:
                    delay = last + self.net.rules.interval(host) - self.clock()
                    if delay > 0:
                        await self.sleep(delay)
                if finished.is_set():
                    return
                self.net.last[host] = self.clock()
                await resume()
            await finished.wait()
