"""Registration shared by the handler decorators and daemon dispatch."""

from collections.abc import Awaitable, Callable

from mcp.server.mcpserver.tools.tool_manager import ToolManager
from starlette.responses import StreamingResponse

from hearth.tools.reply import Reply

type ToolResult = Reply | StreamingResponse

tool_manager = ToolManager()
cli_manager = ToolManager()


def tool[**P](
    *, description: str, name: str | None = None
) -> Callable[[Callable[P, Awaitable[ToolResult]]], Callable[P, Awaitable[ToolResult]]]:
    def register(fn: Callable[P, Awaitable[ToolResult]]) -> Callable[P, Awaitable[ToolResult]]:
        tool_manager.add_tool(fn, name=name, description=description, structured_output=False)
        return fn

    return register


def cli_tool[**P](fn: Callable[P, Awaitable[Reply]]) -> Callable[P, Awaitable[Reply]]:
    cli_manager.add_tool(fn, structured_output=False)
    return fn
