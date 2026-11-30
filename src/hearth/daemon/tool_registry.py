"""Build the installed tool catalog and validate calls with the pinned MCP SDK."""

import importlib
from collections.abc import Awaitable, Callable
from functools import cache
from hashlib import sha256

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.mcpserver.tools.tool_manager import ToolManager
from mcp.types import Tool
from pydantic import TypeAdapter
from starlette.responses import StreamingResponse

from hearth import registry
from hearth.daemon.reply_protocol import Reply, ReplyCall, ToolCatalog
from hearth.tool_schema import lean_schema
from hearth.tool_sets import ToolSet, listed

type ToolResult = Reply | StreamingResponse

_tools = ToolManager()
_cli_tools = ToolManager()
_tool_list = TypeAdapter(tuple[Tool, ...])


def tool[**P](
    *, description: str, name: str | None = None
) -> Callable[[Callable[P, Awaitable[ToolResult]]], Callable[P, Awaitable[ToolResult]]]:
    def register(fn: Callable[P, Awaitable[ToolResult]]) -> Callable[P, Awaitable[ToolResult]]:
        _tools.add_tool(fn, name=name, description=description, structured_output=False)
        return fn

    return register


def cli_tool[**P](fn: Callable[P, Awaitable[Reply]]) -> Callable[P, Awaitable[Reply]]:
    _cli_tools.add_tool(fn, structured_output=False)
    return fn


@cache
def load_tools() -> None:
    # Keep catalog order stable. These modules register without loading the engine.
    importlib.import_module("hearth.daemon.tool_handlers")
    importlib.import_module("hearth.daemon.library_tools")


@cache
def catalog(tool_set: ToolSet) -> ToolCatalog:
    load_tools()
    names = listed(tool_set)
    # A registered tool (the priced offers) is listed first, as `offers` always was.
    added = tuple(
        entry.definition()
        for entry in registry.loaded().tools
        if names is None or entry.name in names
    )
    tools = added + tuple(
        Tool(
            name=item.name,
            description=item.description,
            input_schema=lean_schema(item.parameters),
        )
        for item in _tools.list_tools()
        if names is None or item.name in names
    )
    return ToolCatalog(
        revision=sha256(_tool_list.dump_json(tools, by_alias=True)).hexdigest()[:16],
        tools=tuple(item.model_dump(mode="json", by_alias=True) for item in tools),
    )


async def run(name: str, body: ReplyCall) -> ToolResult:
    entry = registry.tool(name)
    if entry is None and name == registry.ABSENT_TOOL:
        raise ToolError(registry.NOT_INSTALLED)
    if body.source == "mcp":
        names = listed(body.tool_set)
        published = entry.name if entry else name
        if (
            names is not None
            and published not in names
            and (entry is not None or _tools.get_tool(name) is not None)
        ):
            raise ToolError(
                f"{name} is outside the {body.tool_set} tool set. "
                "Reconnect with hearth mcp --tools all."
            )
    if entry is not None:
        return await entry.dispatch(name, body)
    manager = _cli_tools if body.source == "cli" and _cli_tools.get_tool(name) else _tools
    context: Context[None, None] = Context()
    result = await manager.call_tool(name, body.arguments, context)
    if not isinstance(result, (Reply, StreamingResponse)):
        raise UnexpectedToolError(f"Error executing tool {name}")
    return result
