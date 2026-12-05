"""Install request admission before child targets (frames/workers) start executing."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from playwright.async_api import CDPSession, Error

from hearth.egress.browser_errors import browser_error_label

log = logging.getLogger(__name__)


class ChildSession:
    def __init__(self, parent: CDPSession | ChildSession, identifier: str) -> None:
        self.parent = parent
        self.identifier = identifier
        self._sequence = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._handlers: dict[str, list[Callable[[dict[str, Any]], None]]] = {}

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._sequence += 1
        identifier = self._sequence
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[identifier] = future
        try:
            await self.parent.send(
                "Target.sendMessageToTarget",
                {
                    "sessionId": self.identifier,
                    "message": json.dumps(
                        {"id": identifier, "method": method, "params": params or {}}
                    ),
                },
            )
            return await future
        finally:
            self._pending.pop(identifier, None)

    def on(self, method: str, handler: Callable[[dict[str, Any]], None]) -> None:
        self._handlers.setdefault(method, []).append(handler)

    def receive(self, message: str) -> None:
        data = json.loads(message)
        if "id" in data:
            future = self._pending.get(data["id"])
            if future is not None and not future.done():
                if "error" in data:
                    future.set_exception(
                        Error(f"Child CDP command failed: {data['error']['message']}")
                    )
                else:
                    future.set_result(data.get("result", {}))
        else:
            for handler in self._handlers.get(data.get("method", ""), ()):
                handler(data.get("params", {}))

    def close(self) -> None:
        for future in self._pending.values():
            future.cancel()


Session = CDPSession | ChildSession


class TargetGuard:
    def __init__(self, paused: Callable[[dict[str, Any], Session], None]) -> None:
        self.paused = paused
        self._children: dict[str, ChildSession] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self.closed_child_targets = 0

    async def block_shared_workers(self, parent: CDPSession, context: str) -> None:
        def attached(event: dict[str, Any]) -> None:
            info = event["targetInfo"]
            if info.get("browserContextId", context) != context:
                return
            task = asyncio.create_task(self._close_target(parent, info["targetId"], info["type"]))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        parent.on("Target.attachedToTarget", attached)
        # Shared workers are not descendants of the page target; stop them before execution.
        await parent.send(
            "Target.setAutoAttach",
            {
                "autoAttach": True,
                "waitForDebuggerOnStart": True,
                "flatten": True,
                "filter": [{"type": "shared_worker"}, {"exclude": True}],
            },
        )

    async def _close_target(self, parent: Session, target: str, kind: str) -> None:
        try:
            await parent.send("Target.closeTarget", {"targetId": target})
            self.closed_child_targets += 1
            log.debug("Closed unguarded browser target type=%s", kind)
        except Error as error:
            label = browser_error_label(error)
            log.debug("Child target already closed type=%s (%s)", kind, label)

    async def install(self, parent: Session) -> None:
        parent.on("Target.attachedToTarget", lambda event: self._attached(parent, event))
        parent.on("Target.receivedMessageFromTarget", self._received)
        parent.on("Target.detachedFromTarget", self._detached)
        await parent.send(
            "Target.setAutoAttach",
            {
                "autoAttach": True,
                "waitForDebuggerOnStart": True,
                "flatten": False,
            },
        )

    def _received(self, event: dict[str, Any]) -> None:
        child = self._children.get(event["sessionId"])
        if child:
            child.receive(event["message"])

    def _detached(self, event: dict[str, Any]) -> None:
        child = self._children.pop(event["sessionId"], None)
        if child:
            child.close()

    def _attached(self, parent: Session, event: dict[str, Any]) -> None:
        child = ChildSession(parent, event["sessionId"])
        self._children[event["sessionId"]] = child
        task = asyncio.create_task(
            self._start(child, event["targetInfo"]["targetId"], event["targetInfo"]["type"])
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _start(self, child: ChildSession, target: str, kind: str = "unknown") -> None:
        try:
            child.on("Fetch.requestPaused", lambda event: self.paused(event, child))
            await child.send(
                "Fetch.enable",
                {
                    "patterns": [
                        {"urlPattern": "*", "requestStage": "Request"},
                    ]
                },
            )
            await self.install(child)
            await child.send("Runtime.runIfWaitingForDebugger")
        except (Error, ValueError) as exc:
            label = browser_error_label(exc)
            log.debug(
                "Cannot guard child browser target type=%s (%s); closing it",
                kind,
                label,
            )
            await self._close_target(child.parent, target, kind)

    async def close(self) -> None:
        for child in tuple(self._children.values()):
            child.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
