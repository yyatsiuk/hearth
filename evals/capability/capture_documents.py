"""Track document requests through HTTP redirects, popup creation and response completion."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

from playwright.async_api import CDPSession, Error

type Key = tuple[str, str]
type Event = dict[str, Any]


class Documents:
    """Fetch events are browser-wide; Network completion events belong to the page target."""

    def __init__(self, browser: CDPSession, errors: list[Exception]) -> None:
        self.browser = browser
        self.pages: set[str] = set()
        self.listeners: dict[str, asyncio.Task[None]] = {}
        self.sessions: dict[str, str] = {}
        self.errors = errors
        self.inflight: dict[Key, asyncio.Event] = {}
        # Documents resumed to the network, now waiting only for their completion event.
        self.sent: set[Key] = set()

    async def install(self) -> None:
        self.browser.on("Target.targetCreated", self.created)
        self.browser.on("Target.targetDestroyed", lambda e: self._remove(e["targetId"]))
        self.browser.on("Target.receivedMessageFromTarget", self.message)
        self.browser.on("Target.detachedFromTarget", self.detached)
        await self.browser.send(
            "Target.setDiscoverTargets",
            {"discover": True, "filter": [{"type": "page"}, {"exclude": True}]},
        )

    def created(self, event: Event) -> None:
        target = event["targetInfo"]["targetId"]
        self.pages.add(target)

    async def _listen(self, target: str) -> None:
        # A popup's first request can precede its Playwright Page. Attach by CDP target ID
        # while Fetch holds the request, so even its first redirect and finish are observed.
        child = await self.browser.send(
            "Target.attachToTarget", {"targetId": target, "flatten": False}
        )
        session = child["sessionId"]
        self.sessions[session] = target
        # Chromium can delay the reply until the first navigation commits. The command
        # must be sent before Fetch resumes that request, without waiting for its reply.
        await self.browser.send(
            "Target.sendMessageToTarget",
            {
                "sessionId": session,
                "message": '{"id":1,"method":"Network.enable"}',
            },
        )

    def message(self, event: Event) -> None:
        session = event["sessionId"]
        message = json.loads(event["message"])
        if message.get("id") == 1 and "error" in message:
            self.errors.append(Error(message["error"]["message"]))
        elif message.get("method") in {"Network.loadingFinished", "Network.loadingFailed"} and (
            target := self.sessions.get(session)
        ):
            self.done((target, message["params"]["requestId"]))

    def detached(self, event: Event) -> None:
        session = event["sessionId"]
        if target := self.sessions.pop(session, None):
            self._remove(target)

    def _remove(self, target: str) -> None:
        self.pages.discard(target)
        self.listeners.pop(target, None)
        for key in list(self.inflight):
            if key[0] == target:
                self.done(key)

    def done(self, key: Key) -> None:
        self.sent.discard(key)
        if finished := self.inflight.pop(key, None):
            finished.set()

    async def send(self, key: Key, resume: Callable[[], Awaitable[object]]) -> None:
        self.sent.add(key)
        await resume()

    async def track(self, key: Key, navigate: Callable[[asyncio.Event], Awaitable[None]]) -> None:
        target, _ = key
        # A later top-level request replaces the target's sent documents. Chromium can omit a
        # popup document's loadingFinished, which would hold its host slot until the target closes.
        for sent in [other for other in self.sent if other[0] == target]:
            self.done(sent)
        # Chromium reuses the Network ID on redirects. Release the previous host first.
        self.done(key)
        finished = self.inflight[key] = asyncio.Event()
        try:
            if target not in self.listeners:
                self.listeners[target] = asyncio.create_task(self._listen(target))
            await self.listeners[target]
            await navigate(finished)
        finally:
            if self.inflight.get(key) is finished:
                self.done(key)
