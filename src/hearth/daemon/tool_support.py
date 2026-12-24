"""Per-call context for installed tool handlers."""

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import Request
from pydantic import BaseModel

from hearth.engine.document.outside_text import META as OUTSIDE
from hearth.models import Document, SearchResponse
from hearth.tools.reply import Reply, ReplyCall
from hearth.tools.requests import (
    EvidenceAnswer,
    EvidenceRead,
    EvidenceReadRequest,
    EvidenceRequest,
    ScrapeRequest,
    SearchRequest,
)

if TYPE_CHECKING:
    from hearth.daemon.scrape_call import Reads


@dataclass(frozen=True)
class ToolCall:
    body: ReplyCall
    request: Request
    reads: "Reads"
    named_question: str | None = None

    async def scrape(self, body: ScrapeRequest) -> Document:
        document = await self.reads.scrape(body, self.request)
        block = document.block
        if self.body.allow_local and block is not None and block.kind == "private_address":
            suggestion = f"--allow-local only applies to file:// URLs. {block.suggestion}"
            return document.model_copy(
                update={"block": block.model_copy(update={"suggestion": suggestion})}
            )
        return document

    async def search(self, body: SearchRequest) -> SearchResponse:
        return await self.reads.search(body, self.request)

    async def evidence(self, body: EvidenceRequest) -> EvidenceAnswer:
        from hearth.daemon import evidence_answer  # noqa: PLC0415 - tool execution only

        service = self.reads.service
        return await evidence_answer.run(
            service.engine,
            service.gate,
            body,
            self.request,
            service.search,
            service.cache.kept,
        )

    async def evidence_read(
        self, body: EvidenceReadRequest, *, enough: bool = False
    ) -> EvidenceRead:
        from hearth.daemon import evidence  # noqa: PLC0415 - tool execution only

        service = self.reads.service
        settings = service.gate.settings
        connected = (
            service.connected
            if self.named_question
            and not self.body.public_only
            and settings.connected_any_site.enabled
            and (body.source == "cli" or settings.connected_mcp)
            else None
        )
        read = await evidence.run(
            service.engine,
            settings,
            body,
            self.request,
            spares=settings.evidence_spares,
            enough=settings.evidence_enough if enough else None,
            connected=connected,
            question=self.named_question,
        )
        if not self.named_question or self.body.public_only:
            return read
        # Pages the caller named are read through a connected Chrome, so they may name it.
        for i, page in enumerate(read.pages):
            if page.document is None:
                continue
            noted = await self.reads.offer.noted(page.document, page.url, body.source)
            if noted is not page.document:
                pages = (
                    *read.pages[:i],
                    page.model_copy(update={"document": noted}),
                    *read.pages[i + 1 :],
                )
                return read.model_copy(update={"pages": pages})
        return read

    async def finish[**P](
        self,
        render: Callable[P, str],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Reply:
        return Reply(text=await asyncio.to_thread(render, *args, **kwargs))

    async def model_reply(
        self, model: BaseModel, render: Callable[[], str], *, failed: bool = False
    ) -> Reply:
        if self.body.json_output and isinstance(model, Document) and OUTSIDE in model.meta:
            # Kept for a query's passages only; the JSON of a read is its main text.
            meta = {key: value for key, value in model.meta.items() if key != OUTSIDE}
            model = model.model_copy(update={"meta": meta})
        text = await (
            asyncio.to_thread(model.model_dump_json, indent=2)
            if self.body.json_output
            else asyncio.to_thread(render)
        )
        return Reply(text=text, failed=failed)


current: ContextVar[ToolCall] = ContextVar("current_tool_call")
