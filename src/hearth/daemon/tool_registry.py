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
    from hearth.offers import FAMILY_KINDS, offer_tool  # noqa: PLC0415

    load_tools()
    names = listed(tool_set)
    registered = _tools.list_tools()
    schemas = {item.name: item.parameters for item in registered if item.name in FAMILY_KINDS}
    offers = (offer_tool(schemas),) if names is None or "offers" in names else ()
    tools = offers + tuple(
        Tool(
            name=item.name,
            description=item.description,
            input_schema=lean_schema(item.parameters),
        )
        for item in registered
        if item.name not in FAMILY_KINDS and (names is None or item.name in names)
    )
    return ToolCatalog(
        revision=sha256(_tool_list.dump_json(tools, by_alias=True)).hexdigest()[:16],
        tools=tuple(item.model_dump(mode="json", by_alias=True) for item in tools),
    )


async def run(name: str, body: ReplyCall) -> ToolResult:
    from hearth.offers import CAR_TOPICS, offer_arguments, offer_family  # noqa: PLC0415

    family = offer_family(name, body.arguments)
    if body.source == "mcp":
        names = listed(body.tool_set)
        published = "offers" if family else name
        if (
            names is not None
            and published not in names
            and (published == "offers" or _tools.get_tool(name) is not None)
        ):
            raise ToolError(
                f"{name} is outside the {body.tool_set} tool set. "
                "Reconnect with hearth mcp --tools all."
            )
    if name == "offers":
        if family is None:
            raise ToolError("Provide a supported offers kind.")
        if family == "homes":
            from hearth.daemon.offer_homes import home_offers  # noqa: PLC0415

            return await home_offers(body)
        if family == "products":
            from hearth.daemon.offer_products import product_offers  # noqa: PLC0415

            return await product_offers(body)
        if family == "jobs":
            from hearth.daemon.offer_jobs import job_offers  # noqa: PLC0415

            return await job_offers(body)
        if family == "cars" and body.arguments.get("kind") in CAR_TOPICS:
            from hearth.daemon.offer_cars import car_offers  # noqa: PLC0415

            return await car_offers(body)
        name = family
        arguments = offer_arguments(family, body.arguments)
    else:
        arguments = body.arguments
    manager = _cli_tools if body.source == "cli" and _cli_tools.get_tool(name) else _tools
    context: Context[None, None] = Context()
    result = await manager.call_tool(name, arguments, context)
    if not isinstance(result, (Reply, StreamingResponse)):
        raise UnexpectedToolError(f"Error executing tool {name}")
    return result
