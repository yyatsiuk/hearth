"""Calls of the installed `scrape` tool as the daemon sees them, for early-answer tests."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

from hearth.daemon import early_reads
from hearth.daemon.documents import AdmittedEngine
from hearth.daemon.tool_support import ToolCall, current
from hearth.engine import Engine
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource
from hearth.reading.early_answer import holding_tab, rendering
from hearth.reading.focus import focused
from hearth.reading.request_budget import current_budget
from hearth.request_context import client_scope
from hearth.tools.reply import ReplyCall
from hearth.tools.requests import ScrapeRequest

PAGE = "https://docs.example.org/ferry"
QUESTION = "When does the evening ferry leave the north pier?"
ANSWER = "The evening ferry leaves the north pier at 19:40 on weekdays."
LATER = "Tickets are sold on board."


def page(text: str, *, url: str = PAGE, status: str = "ok") -> Document:
    return Document(
        url=url,
        final_url=url,
        status=cast(Any, status),
        markdown=text,
        title="Ferry",
        tier="browser",
        fetched_at=datetime.now(UTC),
    )


class LoadingPage:
    """A browser read that offers its text at once and finishes when the test lets it."""

    def __init__(
        self,
        finished: Document | Exception | None = None,
        *,
        offers: bool = True,
        raw: RawResource | None = None,
    ) -> None:
        self.finished = finished or page(f"{ANSWER}\n\n{LATER}")
        self.offers, self.raw = offers, raw
        self.release = asyncio.Event()
        self.begun = asyncio.Event()
        self.calls = 0
        self.ended_early = 0

    async def __call__(
        self, url: str, options: ScrapeOptions, deadline: float, **_: object
    ) -> ScrapeResult:
        self.calls += 1
        self.begun.set()
        if (budget := current_budget.get()) is not None:
            budget.timing.site.start()
        slot = rendering()
        with holding_tab():
            if slot is not None and self.offers and self.calls == 1:
                slot.offer(page(ANSWER))
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.ended_early += 1
                raise
        if isinstance(self.finished, Exception):
            raise self.finished
        return ScrapeResult(self.finished, raw=self.raw)


@contextmanager
def tool_call(*, json_output: bool = False) -> Iterator[None]:
    body = ReplyCall(cwd="/", arguments={}, source="cli", json_output=json_output)
    token = current.set(ToolCall(body, cast(Any, None), cast(Any, None)))
    try:
        yield
    finally:
        current.reset(token)


async def ask(
    engine: Engine,
    question: str | None = QUESTION,
    *,
    session: int | None = 1,
    url: str = PAGE,
    **options: Any,
) -> Document:
    request = cast(
        ScrapeRequest,
        SimpleNamespace(url=url, options=ScrapeOptions(**options), save_to=None, browser="auto"),
    )
    with client_scope(session), tool_call(), focused(question, 30_000):
        return await early_reads.read(AdmittedEngine(engine, engine.gate), request)
