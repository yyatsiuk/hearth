"""Stdio MCP facade. The installed daemon owns tool definitions and finished replies."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp.types import INTERNAL_ERROR, CallToolResult, TextContent, Tool
from pydantic import ValidationError

from hearth import __version__
from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.mcp.packaged_catalog import held_tools, packaged_catalog
from hearth.mcp.session_build import SessionBuild, hold_catalog, install_changed
from hearth.tools.error_text import SESSION_OUTDATED, incomplete_request
from hearth.tools.service_errors import DaemonUnavailable, ServiceError
from hearth.tools.sets import ToolSet, instructions

if TYPE_CHECKING:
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


class _Server(MCPServer[None]):
    # Every tool until `main` selects the connection's set (in-process callers reach all).
    _tool_set: ToolSet = "all"
    _startup_settings: Settings | None = None
    _seen: ToolCatalog | None = None
    _announced: str = ""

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
        if state != "outdated":
            try:
                return await self._reply(name, arguments)
            except ImportError:
                if not install_changed():
                    raise
        return CallToolResult(content=[TextContent(type="text", text=_OUTDATED)])

    async def _reply(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        try:
            from hearth.daemon.one_shot import reply_once  # noqa: PLC0415
            from hearth.tools.reply import ReplyCall  # noqa: PLC0415

            reply = await reply_once(
                name, ReplyCall(cwd=str(Path.cwd()), arguments=arguments, tool_set=self._tool_set)
            )
        except (DaemonUnavailable, ServiceError, ValidationError, ValueError, OSError) as exc:
            from hearth.tools.errors import could_not_complete  # noqa: PLC0415

            return CallToolResult(content=[TextContent(type="text", text=could_not_complete(exc))])
        notice = await self._catalog_notice(reply.catalog)
        if reply.tool_error:
            raise ToolError(f"{reply.text}\n{notice}" if notice else reply.text)
        content = [TextContent(type="text", text=reply.text)]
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
