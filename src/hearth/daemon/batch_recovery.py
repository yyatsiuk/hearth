"""Consume the finished batch reply or recover complete rows after an interrupted transfer."""

import asyncio
from datetime import UTC, datetime

import httpx

from hearth.daemon.batch_protocol import (
    BATCH_REPLY_TIMEOUT_S,
    BATCH_ROW,
    BatchReplyStart,
    batch_lines,
)
from hearth.daemon.reply_protocol import Reply
from hearth.document_output import render_batch
from hearth.models import Document


async def read_rendered_batch(response: httpx.Response) -> Reply:
    start: BatchReplyStart | None = None
    docs: dict[int, Document] = {}
    try:
        async with asyncio.timeout(BATCH_REPLY_TIMEOUT_S):
            async for line in batch_lines(response):
                if start is None:
                    start = BatchReplyStart.model_validate_json(line)
                elif line.startswith(b"{"):
                    return Reply.model_validate_json(line)
                else:
                    index, doc = BATCH_ROW.validate_json(line)
                    if not 0 <= index < len(start.urls) or index in docs:
                        raise httpx.RemoteProtocolError("Invalid batch page index")
                    docs[index] = doc
            raise httpx.RemoteProtocolError("Batch ended without the final reply")
    except (httpx.HTTPError, ValueError, TimeoutError):
        if start is None:
            raise
    return await asyncio.to_thread(_recover, start, docs)


def _recover(start: BatchReplyStart, docs: dict[int, Document]) -> Reply:
    count = len(docs)
    reason = (
        f"Page not received. The batch transfer ended after {count} of {len(start.urls)} pages."
    )
    now = datetime.now(UTC)
    ordered = tuple(
        docs[i]
        if i in docs
        else Document(url=url, final_url=url, status="error", error=reason, fetched_at=now)
        for i, url in enumerate(start.urls)
    )
    text = render_batch(ordered, start.max_chars_each, start.query)
    if count == len(start.urls):
        text += "\n\nThe batch transfer ended before the final reply."
    return Reply(
        text=text,
        failed=count < len(start.urls) or any(not d.ok for d in ordered),
        catalog=start.catalog,
    )
