"""CLI and MCP entry points that open a transport only when a request is made."""

import asyncio
from typing import TYPE_CHECKING

from pydantic import ValidationError

if TYPE_CHECKING:
    from hearth.daemon.reply_protocol import Reply, ReplyCall, ToolCatalog
    from hearth.models import Frozen
    from hearth.tools.sets import ToolSet


class DaemonUnavailable(RuntimeError):
    """A normal client-visible startup or transport failure."""


class ServiceError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def request_sync(method: str, endpoint: str, body: "Frozen | None" = None) -> object:
    """CLI boundary: one event loop and one connection for a command."""
    from hearth.daemon.client import _request_once  # noqa: PLC0415

    try:
        return asyncio.run(_request_once(method, endpoint, body))
    except ValidationError as exc:
        raise ServiceError("Invalid daemon response") from exc


async def reply_once(name: str, call: "ReplyCall") -> "Reply":
    from hearth.daemon.client import ServiceClient  # noqa: PLC0415

    client = ServiceClient()
    # The request checks the installed daemon already.
    async with client._http:
        return await client.reply(name, call)


async def catalog_once(tool_set: "ToolSet") -> "ToolCatalog":
    from hearth.daemon.client import ServiceClient  # noqa: PLC0415

    client = ServiceClient()
    async with client._http:
        return await client.tool_catalog(tool_set)
