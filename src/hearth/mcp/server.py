"""Stdio MCP facade. The installed daemon owns tool definitions and finished replies."""

from __future__ import annotations

import asyncio
import io
import os
import select
import sys
from collections.abc import AsyncIterator, Buffer, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from functools import partial
from inspect import Parameter, Signature, signature
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, TextIO

import anyio
from anyio.abc import ObjectSendStream
from mcp.server import stdio
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp.shared.message import ServerMessageMetadata, SessionMessage
from mcp.types import (
    INTERNAL_ERROR,
    CallToolResult,
    ContentBlock,
    ImageContent,
    JSONRPCError,
    JSONRPCRequest,
    JSONRPCResponse,
    RequestId,
    TextContent,
    Tool,
)
from pydantic import ValidationError

from hearth import __version__
from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.mcp.packaged_catalog import held_tools, packaged_catalog
from hearth.mcp.session_build import SessionBuild, hold_catalog, install_changed, restart_notice
from hearth.tools.error_text import SESSION_OUTDATED, incomplete_request
from hearth.tools.service_errors import DaemonUnavailable, ServiceError
from hearth.tools.sets import ToolSet, instructions

if TYPE_CHECKING:
    from mcp.shared._stream_protocols import ReadStream, WriteStream

    from hearth.tools.reply import ToolCatalog

session_build = SessionBuild()
_OUTDATED = incomplete_request(SESSION_OUTDATED)


async def _after_initialized(
    ctx: ServerRequestContext[Any, Any], call_next: CallNext
) -> HandlerResult:
    result = await call_next(ctx)
    if ctx.method == "notifications/initialized" and ctx.request_id is None:
        session_build.start()
    return result


class _Stdin(io.RawIOBase):
    """The host keeps stdin open until exit. A private pipe wakes the SDK's readline."""

    def __init__(self, wire: BinaryIO, wake: int) -> None:
        if sys.platform == "win32":
            raise NotImplementedError("Windows has no poll(); it serves stdin through the SDK")
        self.wire = wire.fileno()
        self.poll = select.poll()
        for fd in (self.wire, wake):
            self.poll.register(fd, select.POLLIN)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer, /) -> int:
        if sys.platform == "win32":
            raise NotImplementedError("Windows has no readv(); it serves stdin through the SDK")
        if self.wire in dict(self.poll.poll()):
            return os.readv(self.wire, [buffer])
        return 0


class _Drain(ObjectSendStream[SessionMessage]):
    def __init__(self, output: WriteStream[SessionMessage], wake: int) -> None:
        self.output = output
        self.wake = wake
        self.notice: str | None = None
        self._woken = False
        self.pending: set[RequestId] = set()
        self.idle = asyncio.Event()
        self.idle.set()

    async def settled(self, request_id: RequestId) -> None:
        self.pending.discard(request_id)
        if not self.pending:
            self.idle.set()
            # While an earlier call finishes, a retry on the same pipe can still be answered.
            if self.notice is not None and not self._woken:
                os.write(self.wake, b"x")
                self._woken = True

    async def accept(
        self,
        source: ReadStream[SessionMessage | Exception],
        requests: ObjectSendStream[SessionMessage | Exception],
    ) -> None:
        async with requests:
            async for item in source:
                if isinstance(item, SessionMessage) and isinstance(item.message, JSONRPCRequest):
                    request_id = item.message.id
                    self.pending.add(request_id)
                    self.idle.clear()
                    item.metadata = ServerMessageMetadata(
                        on_request_unanswered=partial(self.settled, request_id)
                    )
                await requests.send(item)
            # SDK dispatch cancels live handlers on EOF. Only publish our synthetic EOF
            # once each accepted request has sent a response or its caller cancelled it.
            if self.notice is not None:
                await self.idle.wait()

    async def send(self, item: SessionMessage) -> None:
        await self.output.send(item)
        if (
            isinstance(item.message, (JSONRPCResponse, JSONRPCError))
            and item.message.id is not None
        ):
            await self.settled(item.message.id)

    async def aclose(self) -> None:
        await self.output.aclose()


def _supports_stdin_diversion() -> bool:
    # Windows cannot poll a pipe and wake a blocked read, so it has no drain: the SDK serves
    # the session, and a call after an update is answered with the "could not follow" text.
    if sys.platform == "win32":
        return False
    # Only take ownership of stdin with the SDK contract our drain was written for.
    try:
        claim = signature(stdio._claim_fd)
        diversion = signature(stdio._open_stdin_diversion)
    except (AttributeError, TypeError, ValueError):
        return False
    parameters = [
        Parameter(name, Parameter.POSITIONAL_OR_KEYWORD, annotation=annotation)
        for name, annotation in (
            ("fd", int),
            ("stream", TextIO),
            ("mode", Literal["rb", "wb"]),
            ("open_diversion", Callable[[], int]),
        )
    ]
    claimed = tuple[BinaryIO, Callable[[], None] | None]
    return claim == Signature(parameters, return_annotation=claimed) and diversion == Signature(
        return_annotation=int
    )


@contextmanager
def _stdin() -> Iterator[tuple[io.TextIOWrapper, int]]:
    # Retain the SDK's diversion of fd 0 away from the protocol pipe for child processes.
    wire, restore = stdio._claim_fd(0, sys.stdin, "rb", stdio._open_stdin_diversion)
    try:
        read, write = os.pipe()
        try:
            with io.TextIOWrapper(
                io.BufferedReader(_Stdin(wire, read)), encoding="utf-8", errors="replace"
            ) as lines:
                yield lines, write
        finally:
            os.close(write)
            os.close(read)
    finally:
        if restore is not None:
            restore()


@asynccontextmanager
async def _draining_stdio() -> AsyncIterator[tuple[ReadStream[SessionMessage | Exception], _Drain]]:
    with _stdin() as (lines, wake):
        async with stdio.stdio_server(stdin=anyio.wrap_file(lines)) as (source, output):
            drain = _Drain(output, wake)
            send, receive = anyio.create_memory_object_stream[SessionMessage | Exception](0)
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(drain.accept, source, send)
                yield receive, drain
            # stdio_server joins its writer here, including its last stdout.flush().


class _Server(MCPServer[None]):
    # Every tool until `main` selects the connection's set (in-process callers reach all).
    _tool_set: ToolSet = "all"
    _startup_settings: Settings | None = None
    _seen: ToolCatalog | None = None
    _announced: str = ""
    _drain: _Drain | None = None

    async def run_stdio_async(self) -> None:
        if not _supports_stdin_diversion():
            await super().run_stdio_async()
            return
        async with _draining_stdio() as (requests, output):
            self._drain = output
            try:
                await self._lowlevel_server.run(
                    requests, output, self._lowlevel_server.create_initialization_options()
                )
            finally:
                self._drain = None

    def use_tools(self, tool_set: ToolSet, settings: Settings | None = None) -> None:
        self._tool_set = tool_set
        self._startup_settings = settings
        self._seen = None
        self._announced = ""
        self._lowlevel_server.instructions = instructions(tool_set)

    async def list_tools(self) -> list[Tool]:
        state = await session_build.discovery_state()
        if state == "whole" or (state == "not loaded" and not install_changed()):
            try:
                return await self._list_tools()
            except (ImportError, ValueError, OSError):
                if not install_changed():
                    raise
        if self._seen is not None:
            return self._listed(self._seen)
        optional = session_build.optional
        tools = held_tools(
            self._tool_set, optional if isinstance(optional, tuple) else (), self._startup_settings
        )
        if tools:
            return tools
        raise MCPError(code=INTERNAL_ERROR, message=_OUTDATED)

    async def _list_tools(self) -> list[Tool]:
        try:
            if paths().socket.exists():
                # A list may query a running daemon but never starts one.
                from hearth.daemon.client import catalog_once  # noqa: PLC0415

                return self._listed(await catalog_once(self._tool_set))
        except (DaemonUnavailable, ServiceError, ValueError, OSError):
            pass  # Invalid daemon definitions also fall back to this build's catalog.
        except ImportError:
            if not install_changed():
                raise
        optional = session_build.optional
        if isinstance(optional, Exception):
            raise optional
        return self._listed(packaged_catalog(self._tool_set, optional=optional))

    def _listed(self, catalog: ToolCatalog) -> list[Tool]:
        tools = [Tool.model_validate(item) for item in catalog.tools]
        self._seen = catalog
        return tools

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[None, Any] | None = None
    ) -> CallToolResult:
        # Cancelling one request must not cancel the load shared with the next request.
        state = await asyncio.shield(asyncio.wrap_future(session_build.start()))
        notice = self._drain.notice if self._drain is not None else None
        if state != "whole" and notice is None:
            notice = await asyncio.to_thread(restart_notice)
        if state != "outdated" and notice is None:
            try:
                return await self._reply(name, arguments)
            except ImportError:
                notice = await asyncio.to_thread(restart_notice)
                if notice is None:
                    raise
        message = _OUTDATED
        if state != "whole" and notice is not None and self._drain is not None:
            message = notice
            self._drain.notice = notice
        return CallToolResult(content=[TextContent(type="text", text=message)])

    async def _reply(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        try:
            from hearth.daemon.one_shot import reply_once  # noqa: PLC0415
            from hearth.tools.reply import ReplyCall  # noqa: PLC0415

            body = ReplyCall(
                cwd=str(Path.cwd()),
                arguments=arguments,
                tool_set=self._tool_set,
                takes_images=name == "scrape",  # A picture file comes unasked.
            )
            reply = await reply_once(name, body)
        except (DaemonUnavailable, ServiceError, ValidationError, ValueError, OSError) as exc:
            from hearth.tools.errors import could_not_complete  # noqa: PLC0415

            return CallToolResult(content=[TextContent(type="text", text=could_not_complete(exc))])
        notice = await self._catalog_notice(reply.catalog)
        if reply.tool_error:
            raise ToolError(f"{reply.text}\n{notice}" if notice else reply.text)
        # The text leads and stands alone: a client that shows no pictures loses only those.
        content: list[ContentBlock] = [TextContent(type="text", text=reply.text)]
        content += [
            ImageContent(type="image", data=image.data, mime_type=image.media_type)
            for image in reply.images
        ]
        if notice:
            content.append(TextContent(type="text", text=notice))
        return CallToolResult(content=content)

    async def _catalog_notice(self, revision: str) -> str:
        if self._seen is None or revision in {self._seen.revision, self._announced}:
            return ""
        self._announced = revision
        from hearth.daemon.client import catalog_once  # noqa: PLC0415

        try:
            catalog = await catalog_once(self._tool_set)
        except (DaemonUnavailable, ServiceError, ValueError, OSError):
            return "Hearth tool definitions changed. Refresh the tool list or reconnect."
        seen = self._seen
        if seen is None or catalog.revision != revision or seen.revision == revision:
            return ""
        old = {item["name"]: item for item in seen.tools}
        new = {item["name"]: item for item in catalog.tools}
        changed = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
        return "Refresh the tool list or reconnect for updated Hearth tools: " + ", ".join(changed)


server = _Server(
    "hearth",
    version=__version__,
    instructions=instructions("all"),
    log_level="WARNING",
    middleware=[_after_initialized],
)


def lists_packaged_tools() -> bool:
    """Whether the last tool list sent is this build's own. A running daemon supplies the list
    and can hold another's, which the stored opening (hearth.mcp.opening) must not keep."""
    seen, optional = server._seen, session_build.optional
    if seen is None or isinstance(optional, Exception):
        return False
    try:
        return seen.revision == packaged_catalog(server._tool_set, optional=optional).revision
    except (ImportError, ValueError, OSError):
        return False


def main(tool_set: ToolSet | None = None) -> None:
    """Serve over stdio; `tool_set` (the `--tools` argument) overrides `[mcp] tools`."""
    settings = None
    if tool_set is None:
        try:
            settings = Settings()
            tool_set = settings.mcp.tools
        except (ValueError, OSError):
            # The set the home asks for is unknown, so none of its tools is withheld for the
            # life of the session. Calls report the config error through their reply path.
            tool_set = "all"
    hold_catalog()
    server.use_tools(tool_set, settings)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
