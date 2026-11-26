"""Keep the old raw routes intact and offer installed rendering on a separate wire."""

import asyncio
import json
import logging

from fastapi import FastAPI, HTTPException, Request
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from pydantic import ValidationError
from starlette.responses import StreamingResponse

from hearth.daemon import tool_registry
from hearth.daemon.evidence import _disconnected
from hearth.daemon.jobs import JobFailed
from hearth.daemon.reads import Reads
from hearth.daemon.reply_protocol import Reply, ReplyCall, ToolCatalog
from hearth.daemon.tool_registry import ToolResult
from hearth.daemon.tool_support import ToolCall, current
from hearth.offers import offer_family
from hearth.output import OutputPathError
from hearth.tool_errors import could_not_complete, output_refusal
from hearth.tool_sets import ToolSet

log = logging.getLogger(__name__)
_DISCONNECT_SENSITIVE = {
    "batch_scrape",
    "cars",
    "offers",
    "library_sync",
    "cli_library_sync",
    "cli_library_refresh",
}


async def _run(name: str, body: ReplyCall) -> ToolResult:  # noqa: PLR0911 - distinct error envelopes
    try:
        return await tool_registry.run(name, body)
    except ToolError as error:
        cause = error.__cause__
        family = offer_family(name, body.arguments)
        if family == "cars" and isinstance(cause, ValidationError):
            from hearth.cars.reader import argument_error as car_argument_error  # noqa: PLC0415

            return Reply(text=car_argument_error(cause), tool_error=True)
        # The SDK validates the public arguments before the availability handler runs.
        if (
            family == "availability"
            and isinstance(cause, ValidationError)
            and not isinstance(error, UnexpectedToolError)
        ):
            from hearth.availability.arguments import argument_error  # noqa: PLC0415

            return Reply(text=argument_error(cause, body.source), tool_error=True)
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


def register(app: FastAPI, reads: Reads) -> None:
    # Build the catalog with the daemon's environment, after --home has been applied.
    tool_registry.load_tools()

    @app.get("/v1/reply/catalog/{tool_set}")
    async def tool_catalog(tool_set: ToolSet) -> ToolCatalog:
        return tool_registry.catalog(tool_set)

    @app.post("/v1/reply/tools/{name}", response_model=Reply)
    async def tool_reply(name: str, body: ReplyCall, request: Request) -> ToolResult:
        token = current.set(ToolCall(body, request, reads))
        try:
            reply = await (
                _while_connected(name, body, request)
                if name in _DISCONNECT_SENSITIVE
                else _run(name, body)
            )
        finally:
            current.reset(token)
        if isinstance(reply, StreamingResponse):
            return reply
        if body.source == "mcp":
            reply = reply.model_copy(
                update={"catalog": tool_registry.catalog(body.tool_set).revision}
            )
        if reply.tool_error:
            request.state.log_fields = {"status": "error"}
        return reply
