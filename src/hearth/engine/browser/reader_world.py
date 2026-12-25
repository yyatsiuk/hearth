"""Run the reader's layout and scroll functions with Chrome's own DOM bindings."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from playwright.async_api import CDPSession, Error, Page

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.snapshot.direct_line import open_session

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReaderWorld:
    page: Page
    session: CDPSession
    context_id: int

    async def evaluate(self, function: str, *args: str | float) -> Any:
        try:
            reply = await self.session.send(
                "Runtime.callFunctionOn",
                {
                    "executionContextId": self.context_id,
                    "functionDeclaration": function,
                    "arguments": [{"value": arg} for arg in args],
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            )
        except Error as exc:
            # A navigation invalidates this world. Keep the existing read's bounded restart.
            if any(
                s in str(exc) for s in ("Cannot find context", "Execution context was destroyed")
            ):
                raise Error("Page.evaluate: Execution context was destroyed") from exc
            raise
        if details := reply.get("exceptionDetails"):
            message = details.get("exception", {}).get("description") or details["text"]
            raise Error(f"Reader evaluation: {message}")
        return reply["result"].get("value")


@asynccontextmanager
async def reader_world(page: Page) -> AsyncIterator[ReaderWorld]:
    session = await open_session(page)
    try:
        frames = await session.send("Page.getFrameTree")
        world = await session.send(
            "Page.createIsolatedWorld",
            {"frameId": frames["frameTree"]["frame"]["id"], "worldName": "hearth-reader"},
        )
        yield ReaderWorld(page, session, world["executionContextId"])
    finally:
        try:
            await session.detach()
        except Error as exc:
            label = browser_error_label(exc)
            log.debug("Reader session already closed (%s)", label)
