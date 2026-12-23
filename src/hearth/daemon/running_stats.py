"""What only the running daemon knows and `hearth stats` shows: its log lines do not hold it."""

import httpx
from pydantic import ValidationError

from hearth.daemon import loopback
from hearth.daemon.sockets import paths
from hearth.daemon.stats import UsageStats


async def page_core() -> dict[str, int]:
    """The pages of the Rust read, asked of the running daemon; empty when none answers.

    It never starts a daemon: a new one has read no page.
    """
    transport = loopback.transport(paths().socket)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://hearth", timeout=5
    ) as client:
        try:
            response = await client.get("/v1/stats", params={"days": 1})
            response.raise_for_status()
            return UsageStats.model_validate(response.json()).page_core
        except (httpx.HTTPError, ValidationError, ValueError):
            return {}
