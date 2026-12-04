"""The existing JSON batch array and an opt-in stream carrying indexed documents."""

from collections.abc import AsyncIterator

import httpx
from pydantic import Field, TypeAdapter

from hearth.models import READ_WALL_S, Document, Frozen

BATCH_MEDIA = "application/x-ndjson"
BATCH_REPLY_MEDIA = "application/x-hearth-batch-reply+ndjson"
BATCH_LIMIT_S = READ_WALL_S
BATCH_REPLY_TIMEOUT_S = 130
BATCH_ROW = TypeAdapter(tuple[int, Document])


class BatchReplyStart(Frozen):
    """First frame of a rendered batch stream, followed by indexed rows and the final Reply."""

    urls: tuple[str, ...] = Field(min_length=1, max_length=100)
    max_chars_each: int = Field(ge=1)
    query: str | None = None
    catalog: str = ""


async def batch_lines(response: httpx.Response) -> AsyncIterator[bytes | bytearray]:
    # Only LF frames NDJSON. Text line splitters also split Unicode separators in Markdown.
    pending = bytearray()
    async for chunk in response.aiter_bytes():
        first, *tail = chunk.split(b"\n")
        pending.extend(first)
        if tail:
            yield pending
            for line in tail[:-1]:
                yield line
            pending = bytearray(tail[-1])
    if pending:
        raise httpx.RemoteProtocolError("Incomplete batch row")
