"""Run the reader's layout and scroll functions with Chrome's own DOM bindings."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from playwright.async_api import CDPSession, Error, Page

from hearth.engine.browser.page_script import PAGE_LEFT, left, page_session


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
            if left(exc):
                raise Error(PAGE_LEFT) from exc
            raise
        if details := reply.get("exceptionDetails"):
            message = details.get("exception", {}).get("description") or details["text"]
            raise Error(f"Reader evaluation: {message}")
        return reply["result"].get("value")


@asynccontextmanager
async def reader_world(page: Page) -> AsyncIterator[ReaderWorld]:
    async with page_session(page) as session:
        frames = await session.send("Page.getFrameTree")
        world = await session.send(
            "Page.createIsolatedWorld",
            {"frameId": frames["frameTree"]["frame"]["id"], "worldName": "hearth-reader"},
        )
        yield ReaderWorld(page, session, world["executionContextId"])
