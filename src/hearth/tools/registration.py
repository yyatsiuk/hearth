"""Registration shared by the handler decorators and daemon dispatch."""

from collections.abc import Awaitable, Callable

from mcp.server.mcpserver.tools.tool_manager import ToolManager
from mcp.types import ToolAnnotations
from starlette.responses import StreamingResponse

from hearth.tools.reply import Reply

type ToolResult = Reply | StreamingResponse

tool_manager = ToolManager()
cli_manager = ToolManager()

# An agent runs the calls of one message side by side only when each says it reads only.
# Only fields that differ from the MCP defaults (readOnlyHint false, destructiveHint true)
# are set. hearth's own cache and library upkeep are not the user's environment.
READS = ToolAnnotations(read_only_hint=True)
ADDS = ToolAnnotations(destructive_hint=False)  # Writes files, only ever new ones.
# Where a definition keeps the names of arguments only the command line passes.
CLI_ONLY = "cli_only"
# Claude Code writes a reply over 50,000 characters or 25,000 tokens to a file and shows its
# path instead, unless the tool declares its size (code.claude.com/docs/en/mcp, read
# 2026-12-21). hearth bounds its replies itself: a batch at 60,000 characters, a page at the
# caller's `max_chars`, each with its header and notes. A longer page still goes to a file.
REPLY_CHARS = "anthropic/maxResultSizeChars"
LONG_REPLY = 64_000


def tool[**P](
    *,
    description: str,
    name: str | None = None,
    annotations: ToolAnnotations | None = None,
    cli_only: tuple[str, ...] = (),
    long_reply: bool = False,
) -> Callable[[Callable[P, Awaitable[ToolResult]]], Callable[P, Awaitable[ToolResult]]]:
    def register(fn: Callable[P, Awaitable[ToolResult]]) -> Callable[P, Awaitable[ToolResult]]:
        tool_manager.add_tool(
            fn,
            name=name,
            description=description,
            annotations=annotations,
            meta={CLI_ONLY: cli_only, **({REPLY_CHARS: LONG_REPLY} if long_reply else {})},
            structured_output=False,
        )
        return fn

    return register


def cli_tool[**P](fn: Callable[P, Awaitable[Reply]]) -> Callable[P, Awaitable[Reply]]:
    cli_manager.add_tool(fn, structured_output=False)
    return fn
