"""Per-call context for installed tool handlers."""

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import Request
from pydantic import BaseModel

from hearth.daemon.reply_protocol import Reply, ReplyCall
from hearth.daemon.schemas import (
    EvidenceAnswer,
    EvidenceRead,
    EvidenceReadRequest,
    EvidenceRequest,
    ScrapeRequest,
    SearchRequest,
)
from hearth.models import Document, SearchResponse

if TYPE_CHECKING:
    from hearth.daemon.reads import Reads


@dataclass(frozen=True)
class ToolCall:
    body: ReplyCall
    request: Request
    reads: "Reads"
    named_question: str | None = None

    async def scrape(self, body: ScrapeRequest) -> Document:
        return await self.reads.scrape(body, self.request)

    async def search(self, body: SearchRequest) -> SearchResponse:
        return await self.reads.search(body, self.request)

    async def evidence(self, body: EvidenceRequest) -> EvidenceAnswer:
        from hearth.daemon import evidence_answer  # noqa: PLC0415 - tool execution only

        service = self.reads.service
        return await evidence_answer.run(
            service.engine, service.gate, body, self.request, service.search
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
        return await evidence.run(
            service.engine,
            settings,
            body,
            self.request,
            spares=settings.evidence_spares,
            enough=settings.evidence_enough if enough else None,
            connected=connected,
            question=self.named_question,
        )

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
        text = await (
            asyncio.to_thread(model.model_dump_json, indent=2)
            if self.body.json_output
            else asyncio.to_thread(render)
        )
        return Reply(text=text, failed=failed)


current: ContextVar[ToolCall] = ContextVar("current_tool_call")
