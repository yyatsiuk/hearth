"""Stream recovery rows, followed by the installed renderer's normal batch reply."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing

from starlette.responses import StreamingResponse

from hearth.daemon.batch import prepare_output
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA, BATCH_ROW, BatchReplyStart
from hearth.daemon.reply_protocol import Reply
from hearth.daemon.schemas import BatchRequest
from hearth.daemon.tool_registry import catalog
from hearth.daemon.tool_support import ToolCall, current
from hearth.models import Document
from hearth.output.batch import render_batch
from hearth.tools.caller import replying


async def stream_batch(
    call: ToolCall, body: BatchRequest, max_chars_each: int, query: str | None
) -> StreamingResponse:
    output = await prepare_output(body, call.reads.service.settings)
    revision = catalog(call.body.tool_set).revision if body.source == "mcp" else ""
    start = BatchReplyStart(
        urls=body.urls, max_chars_each=max_chars_each, query=query, catalog=revision
    )

    async def frames() -> AsyncIterator[bytes]:
        token = current.set(call)
        try:
            with replying(body.source, "batch_scrape", call.body.tool_set):
                async with aclosing(render_frames()) as stream:
                    async for frame in stream:
                        yield frame
        finally:
            current.reset(token)

    async def render_frames() -> AsyncGenerator[bytes]:
        docs: dict[int, Document] = {}
        yield start.model_dump_json().encode() + b"\n"
        async with aclosing(call.reads.batch_stream(body, call.request, output)) as pages:
            async for index, doc in pages:
                docs[index] = doc
                yield await asyncio.to_thread(BATCH_ROW.dump_json, (index, doc)) + b"\n"
            ordered = tuple(docs[i] for i in range(len(body.urls)))
            text = await asyncio.to_thread(render_batch, ordered, max_chars_each, query)
            # It fails only when no page was read; the text names each one that was not.
            reply = Reply(text=text, failed=not any(doc.ok for doc in ordered), catalog=revision)
            yield await asyncio.to_thread(lambda: reply.model_dump_json().encode()) + b"\n"

    call.request.state.batch_stream = True
    return StreamingResponse(frames(), media_type=BATCH_REPLY_MEDIA)
