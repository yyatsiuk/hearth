"""Stdio MCP facade. The installed daemon owns tool definitions and finished replies."""

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, Tool
from pydantic import ValidationError

from hearth import __version__
from hearth.config import Settings
from hearth.config.daemon_paths import paths
from hearth.mcp.packaged_catalog import packaged_catalog
from hearth.tools.reply import ReplyCall, ToolCatalog
from hearth.tools.service_errors import DaemonUnavailable, ServiceError
from hearth.tools.sets import ToolSet, instructions


class _Server(MCPServer[None]):
    # Every tool until `main` selects the connection's set (in-process callers reach all).
    _tool_set: ToolSet = "all"
    _seen: ToolCatalog | None = None
    _announced: str = ""

    def use_tools(self, tool_set: ToolSet) -> None:
        self._tool_set = tool_set
        self._seen = None
        self._announced = ""
        self._lowlevel_server.instructions = instructions(tool_set)

    async def list_tools(self) -> list[Tool]:
        try:
            # A list must not start a daemon. An absent socket needs no HTTP transport.
            if paths().socket.exists():
                from hearth.daemon.client import catalog_once  # noqa: PLC0415

                catalog = await catalog_once(self._tool_set)
            else:
                catalog = packaged_catalog(self._tool_set)
            tools = [Tool.model_validate(item) for item in catalog.tools]
        except (DaemonUnavailable, ServiceError, ValueError, OSError):
            catalog = packaged_catalog(self._tool_set)
            tools = [Tool.model_validate(item) for item in catalog.tools]
        self._seen = catalog
        return tools

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[None, Any] | None = None
    ) -> CallToolResult:
        try:
            from hearth.daemon.one_shot import reply_once  # noqa: PLC0415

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
    "hearth", version=__version__, instructions=instructions("all"), log_level="WARNING"
)


def main(tool_set: ToolSet | None = None) -> None:
    """Serve over stdio; `tool_set` (the `--tools` argument) overrides `[mcp] tools`."""
    if tool_set is None:
        try:
            tool_set = Settings().mcp.tools
        except (ValueError, OSError):
            # The set the home asks for is unknown, so none of its tools is withheld for the
            # life of the session. Calls report the config error through their reply path.
            tool_set = "all"
    server.use_tools(tool_set)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
