"""Build the installed tool catalog and validate calls with the pinned MCP SDK."""

import importlib
from functools import cache

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import Tool
from starlette.responses import StreamingResponse

from hearth import registry
from hearth.tools.catalog import finish_catalog
from hearth.tools.registration import ToolResult, cli_manager, tool_manager
from hearth.tools.reply import Reply, ReplyCall, ToolCatalog
from hearth.tools.schema import lean_schema
from hearth.tools.sets import UPFRONT_TOOLS, ToolSet, listed


@cache
def load_tools() -> None:
    # Keep catalog order stable. These modules register without loading the engine.
    importlib.import_module("hearth.daemon.tool_handlers")
    importlib.import_module("hearth.daemon.library_tools")
    importlib.import_module("hearth.daemon.unlock_tool")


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
            _meta={"anthropic/alwaysLoad": True} if item.name in UPFRONT_TOOLS else None,
        )
        for item in tool_manager.list_tools()
        if names is None or item.name in names
    )
    return finish_catalog(tools)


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
            and (entry is not None or tool_manager.get_tool(name) is not None)
        ):
            raise ToolError(
                f"{name} is outside the {body.tool_set} tool set. "
                "Reconnect with hearth mcp --tools all."
            )
    if entry is not None:
        return await entry.dispatch(name, body)
    manager = cli_manager if body.source == "cli" and cli_manager.get_tool(name) else tool_manager
    context: Context[None, None] = Context()
    result = await manager.call_tool(name, body.arguments, context)
    if not isinstance(result, (Reply, StreamingResponse)):
        raise UnexpectedToolError(f"Error executing tool {name}")
    return result
