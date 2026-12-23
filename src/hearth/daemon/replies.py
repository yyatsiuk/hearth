"""Keep the old raw routes intact and offer installed rendering on a separate wire."""

import asyncio
import json
import logging
from contextlib import AbstractContextManager, nullcontext

from fastapi import FastAPI, HTTPException, Request
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from pydantic import ValidationError
from starlette.responses import StreamingResponse

from hearth import registry
from hearth.daemon import single_read, tool_registry
from hearth.daemon.evidence import _disconnected
from hearth.daemon.jobs import JobFailed
from hearth.daemon.scrape_call import Reads
from hearth.daemon.tool_support import ToolCall, current
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_header, render_outline_document
from hearth.output.lean_tables import lean_tables
from hearth.output.paths import OutputPathError
from hearth.reply_memo import one_reply
from hearth.tools.caller import replying
from hearth.tools.errors import could_not_complete, output_refusal
from hearth.tools.registration import ToolResult
from hearth.tools.reply import Reply, ReplyCall, ToolCatalog
from hearth.tools.sets import ToolSet

log = logging.getLogger(__name__)
_DISCONNECT_SENSITIVE = {
    "batch_scrape",
    # A caller that leaves stops waiting; the window stays open for its next call.
    "unlock",
    "library_sync",
    "cli_library_sync",
    "cli_library_refresh",
}


async def _run(name: str, body: ReplyCall) -> ToolResult:
    try:
        return await tool_registry.run(name, body)
    except ToolError as error:
        cause = error.__cause__
        entry = registry.tool(name)
        if entry is not None and (reply := entry.argument_error(name, body, error)) is not None:
            return reply
        if not isinstance(error, UnexpectedToolError):
            return Reply(text=str(error), tool_error=True)
        if isinstance(cause, JobFailed):
            cause = HTTPException(409, str(cause))
        if isinstance(cause, HTTPException):
            detail = json.dumps({"detail": cause.detail}, separators=(",", ":"), ensure_ascii=False)
            cause = ValueError(f"Daemon request failed ({cause.status_code}): {detail}")
        if isinstance(cause, (ValueError, OSError)):
            if body.source == "cli":
                return Reply(text=str(cause), tool_error=True)
            refused = isinstance(cause, OutputPathError) or (
                isinstance(cause, ValidationError)
                and all(
                    isinstance(item.get("ctx", {}).get("error"), OutputPathError)
                    for item in cause.errors(include_input=False)
                )
            )
            return Reply(text=output_refusal(cause) if refused else could_not_complete(cause))
        log.exception("Installed tool %s failed", name)
        return Reply(text=str(error), tool_error=True)


async def _while_connected(name: str, body: ReplyCall, request: Request) -> ToolResult:
    # Cancel pending batch reads or stop scheduling new library jobs when the caller leaves.
    work = asyncio.create_task(_run(name, body))
    gone = asyncio.create_task(_disconnected(request))
    try:
        await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
        return work.result() if work.done() else Reply(text="", failed=True)
    finally:
        gone.cancel()
        if not work.done():
            work.cancel()
        await asyncio.gather(gone, work, return_exceptions=True)


async def _single_reply(name: str, body: ReplyCall, request: Request, reads: Reads) -> ToolResult:
    # Before filesystem validation or rendering can queue in the thread pool. Leave an
    # invalid timeout or missing address to the SDK's normal argument error.
    url = body.arguments.get("url")
    try:
        seconds = ScrapeOptions(timeout_s=body.arguments.get("timeout_s")).timeout_s
    except ValidationError:
        return await _run(name, body)
    if not isinstance(url, str):
        return await _run(name, body)

    def expired(doc: Document) -> Reply:
        request.state.log_fields = {"status": "error", "block": "timeout"}
        if body.json_output:
            return Reply(text=doc.model_dump_json(indent=2), failed=True)
        render = render_outline_document if name == "outline" else render_header
        return Reply(text=render(doc), failed=True)

    return await single_read.bounded(
        request,
        url,
        seconds,
        lambda: _run(name, body),
        expired,
        reads.service.unwinding_reads,
        connected=name in {"scrape", "save"} and body.arguments.get("browser") == "connected",
    )


def register(app: FastAPI, reads: Reads) -> None:
    # Build the catalog with the daemon's environment, after --home has been applied. The
    # offer kinds load here too, before the first read runs their page hooks.
    tool_registry.load_tools()
    registry.loaded()

    def _picking(name: str) -> AbstractContextManager[None]:
        # Pages of these calls are picked from as they arrive (evidence_answer.py).
        return one_reply() if name in {"evidence", "search"} else nullcontext()

    @app.get("/v1/reply/catalog/{tool_set}")
    async def tool_catalog(tool_set: ToolSet) -> ToolCatalog:
        return tool_registry.catalog(tool_set)

    @app.post("/v1/reply/tools/{name}", response_model=Reply)
    async def tool_reply(name: str, body: ReplyCall, request: Request) -> ToolResult:
        token = current.set(ToolCall(body, request, reads))
        # A save of several pages is a batch read; of one page, a single read.
        several = name == "save" and body.arguments.get("urls") is not None
        try:
            with replying(body.source, name, body.tool_set), _picking(name):
                reply = await (
                    _while_connected(name, body, request)
                    if several
                    or name in _DISCONNECT_SENSITIVE
                    or registry.facts(name).stop_on_disconnect
                    else _single_reply(name, body, request, reads)
                    if name in {"scrape", "outline", "save"}
                    else _run(name, body)
                )
        finally:
            current.reset(token)
        if isinstance(reply, StreamingResponse):
            return reply
        if body.source == "mcp":
            revision = tool_registry.catalog(body.tool_set).revision
            reply = reply.model_copy(update={"text": lean_tables(reply.text), "catalog": revision})
        if reply.tool_error:
            request.state.log_fields = {"status": "error"}
        return reply
