"""Hearth's own DevTools connection to the Chrome it started on a port, beside Playwright's.

Playwright passes every DevTools message through its Node.js driver and hands them to Python one
at a time. Six heavy pages made 52,000 messages, and hearth's own short questions stood in line
behind them: an answer the page gave within 4 ms was known 88 ms later on average (2026-12-24).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any, cast
from weakref import WeakKeyDictionary

from playwright.async_api import CDPSession, Error, Page
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

log = logging.getLogger(__name__)

_CLOSED = "Target page, context or browser has been closed"  # Playwright's words: the read retries
_OPEN_S = 5.0
# Chrome is asked for a sign of life this often, and the line is cut when nothing at all comes.
_BEAT_S = 2.0
_SILENT_S = 5.0


class DirectSession:
    """One tab's session on the direct line, with the calls hearth makes of a `CDPSession`."""

    def __init__(self, line: DirectLine, identifier: str) -> None:
        self._line, self._identifier = line, identifier
        self._handlers: dict[str, list[Callable[[dict[str, Any]], object]]] = {}

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._line.send(method, params, self._identifier)

    def on(self, event: str, handler: Callable[[dict[str, Any]], object]) -> None:
        self._handlers.setdefault(event, []).append(handler)

    async def detach(self) -> None:
        # Not waited for: this runs when a read is over, also when its time ran out on this line.
        self._line.let_go(self._identifier)

    def receive(self, method: str, params: dict[str, Any]) -> None:
        for handler in tuple(self._handlers.get(method, ())):
            handler(params)


class DirectLine:
    def __init__(self, socket: ClientConnection) -> None:
        self._socket = socket
        self._sequence = 0
        self._waiting: dict[int, tuple[str, str | None, asyncio.Future[dict[str, Any]]]] = {}
        self._sessions: dict[str, DirectSession] = {}
        self._contexts: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._heard = 0  # messages
        self._reading = asyncio.create_task(self._read())
        self._beating = asyncio.create_task(self._beat())

    @property
    def is_open(self) -> bool:
        return not self._reading.done()

    async def attach(self, target: str) -> DirectSession:
        reply = await self.send("Target.attachToTarget", {"targetId": target, "flatten": True})
        identifier = reply["sessionId"]
        return self._sessions.setdefault(identifier, DirectSession(self, identifier))

    async def hold_new_tabs(self) -> None:
        """Have Chrome stop every new tab until hearth has decided on it.

        Hearth's request checks cover the page it reads, its frames and its workers. A pop-up is
        a tab of its own.
        """
        await self.send(
            "Target.setAutoAttach",
            {
                "autoAttach": True,
                "waitForDebuggerOnStart": True,
                "flatten": True,
                "filter": [{"type": "page"}, {"exclude": True}],
            },
        )

    async def _new_tab(self, session: str, target: dict[str, Any]) -> None:
        # Every read has its own browser context, and hearth opens the first tab in it.
        context = target.get("browserContextId", "")
        ours = context not in self._contexts
        self._contexts.add(context)
        try:
            if not ours:
                # Nobody answers this pause, so nothing the pop-up asks for leaves the machine.
                await self.send("Fetch.enable", session=session)
            # The page that opened a tab stands still until the tab may run.
            await self.send("Runtime.runIfWaitingForDebugger", session=session)
            if ours:
                await self.send("Target.detachFromTarget", {"sessionId": session})
            else:
                await self.send("Target.closeTarget", {"targetId": target["targetId"]})
        except Error as exc:
            log.debug("A new tab ended first (%s)", type(exc).__name__)

    def let_go(self, session: str) -> None:
        self.forget(session)
        if self.is_open:
            self._start(self._detach(session))

    async def _detach(self, session: str) -> None:
        try:
            await self.send("Target.detachFromTarget", {"sessionId": session})
        except Error as exc:
            log.debug("The session had ended (%s)", type(exc).__name__)

    async def _beat(self) -> None:
        """Cut a line that is open and says nothing: Chrome holds every new tab for its answer."""
        while True:
            await asyncio.sleep(_BEAT_S)
            heard = self._heard
            try:
                async with asyncio.timeout(_SILENT_S):
                    await self.send("Browser.getVersion")
            except Error:
                return
            except TimeoutError:
                # After a stall of this process an answer may lie here unread.
                await asyncio.sleep(_SILENT_S / 10)
                if self._heard == heard:
                    log.warning("The direct line to Chrome is silent; reading without it")
                    self._socket.transport.abort()
                    return

    def forget(self, session: str) -> None:
        self._sessions.pop(session, None)
        self._fail(session)

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session: str | None = None
    ) -> dict[str, Any]:
        if not self.is_open:
            raise Error(f"CDPSession.send: {_CLOSED}")
        self._sequence += 1
        identifier = self._sequence
        message: dict[str, Any] = {"id": identifier, "method": method, "params": params or {}}
        if session is not None:
            message["sessionId"] = session
        answer: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[identifier] = method, session, answer
        try:
            await self._socket.send(json.dumps(message))
            return await answer
        except WebSocketException as exc:
            raise Error(f"CDPSession.send: {_CLOSED}") from exc
        finally:
            self._waiting.pop(identifier, None)

    async def _read(self) -> None:
        try:
            async for text in self._socket:
                self._heard += 1
                self._receive(json.loads(text))
        except (OSError, WebSocketException) as exc:
            log.debug("The direct line to Chrome closed (%s)", type(exc).__name__)
        finally:
            self._beating.cancel()
            self._socket.transport.abort()  # also after a fault of ours: Chrome lets its tabs go
            self._fail()
            # A tab whose line is gone has nobody checking its requests. Closed, it is read once
            # more in a new tab, which goes through Playwright alone.
            for page in [page for page, (line, _) in _LINES.items() if line is self]:
                self._start(_close(page))

    def _start(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _receive(self, message: dict[str, Any]) -> None:
        if (identifier := message.get("id")) is not None:
            method, _, answer = self._waiting.get(identifier, ("", None, None))
            if answer is None or answer.done():
                return
            if error := message.get("error"):
                reason = f"Protocol error ({method}): {error.get('message')}"
                answer.set_exception(Error(f"CDPSession.send: {reason}"))
            else:
                answer.set_result(message.get("result", {}))
        elif session := self._sessions.get(message.get("sessionId", "")):
            try:
                session.receive(message["method"], message.get("params", {}))
            except Exception:
                # One handler's fault must not silence every other page on this line.
                log.exception("A DevTools event handler failed")
        elif "sessionId" in message:
            return
        elif message["method"] == "Target.attachedToTarget":
            event = message["params"]
            if event["waitingForDebugger"]:  # not one of hearth's own sessions
                self._start(self._new_tab(event["sessionId"], event["targetInfo"]))
        elif message["method"] == "Target.detachedFromTarget":
            self.forget(message["params"]["sessionId"])

    def _fail(self, session: str | None = None) -> None:
        for method, owner, answer in tuple(self._waiting.values()):
            if (session is None or owner == session) and not answer.done():
                answer.set_exception(Error(f"CDPSession.send: {_CLOSED} ({method})"))

    async def close(self) -> None:
        self._beating.cancel()
        self._reading.cancel()
        await self._socket.close()


# The line and target of each tab hearth opened in a Chrome it can reach directly.
_LINES: WeakKeyDictionary[Page, tuple[DirectLine, str]] = WeakKeyDictionary()


async def _close(page: Page) -> None:
    try:
        await page.close()
    except Error as exc:
        log.debug("The tab had closed (%s)", type(exc).__name__)


def reach(page: Page, line: DirectLine, target: str) -> None:
    _LINES[page] = line, target


def reaches(page: Page) -> bool:
    """Whether hearth has a line to this page's Chrome, which then holds and closes pop-ups."""
    return page in _LINES


def lost(page: Page) -> Error | None:
    """Why a read on the direct line cannot go on, in the words that have it read once more."""
    if not reaches(page) or _LINES[page][0].is_open:
        return None
    return Error(f"CDPSession: {_CLOSED}")


async def open_session(page: Page) -> CDPSession:
    """A DevTools session of the page: on the direct line where it has one, else Playwright's."""
    if not reaches(page):
        return await page.context.new_cdp_session(page)
    line, target = _LINES[page]
    return cast(CDPSession, await line.attach(target))


async def open_line(endpoint: str) -> DirectLine | None:
    """The line to a Chrome that has just started, or none: Playwright then carries everything."""
    try:
        async with asyncio.timeout(_OPEN_S):
            # On this machine compression and pings only cost time, and a snapshot of a long page
            # is tens of megabytes.
            socket = await connect(
                endpoint,
                max_size=None,
                compression=None,
                ping_interval=None,
                close_timeout=0.5,
                proxy=None,
            )
            line = DirectLine(socket)
            try:
                await line.hold_new_tabs()
            except BaseException:
                await line.close()
                raise
            return line
    except (Error, OSError, TimeoutError, WebSocketException) as exc:
        log.warning("No direct line to Chrome (%s); reading without it", type(exc).__name__)
        return None
