"""CLI and MCP entry points that open a transport only when a request is made."""

import asyncio
from typing import TYPE_CHECKING

from pydantic import ValidationError

from hearth.daemon.client import ServiceClient, _request_once
from hearth.tools.service_errors import ServiceError

if TYPE_CHECKING:
    from hearth.models import Frozen
    from hearth.tools.reply import Reply, ReplyCall


def request_sync(method: str, endpoint: str, body: "Frozen | None" = None) -> object:
    """CLI boundary: one event loop and one connection for a command."""
    try:
        return asyncio.run(_request_once(method, endpoint, body))
    except ValidationError as exc:
        raise ServiceError("Invalid daemon response") from exc


async def reply_once(name: str, call: "ReplyCall") -> "Reply":
    client = ServiceClient()
    # The request checks the installed daemon already.
    async with client._http:
        return await client.reply(name, call)
