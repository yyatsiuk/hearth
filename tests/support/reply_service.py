"""Exercise the MCP/CLI reply path against installed tool handlers with fixture operations."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from hearth.config import Settings
from hearth.daemon import client
from hearth.daemon.replies import register
from hearth.daemon.scrape_call import Reads
from hearth.search.budget import bound_batch_response
from hearth.tools.requests import Health, validation_settings


def installed_replies(
    monkeypatch: pytest.MonkeyPatch,
    *,
    settings: Settings | None = None,
    connected: Any = None,
    unlocks: Any = None,
    **operations: Any,
) -> None:
    settings = settings or Settings()
    service = SimpleNamespace(gate=SimpleNamespace(settings=settings), unwinding_reads=set())
    if connected is not None:
        service.connected = connected
    if unlocks is not None:
        service.unlocks = unlocks
    reads = SimpleNamespace(service=service)

    def operation(name: str, handler: Any) -> Any:
        if name == "batch_search":

            async def batch(body: Any, request: Request, *, engine_ranks: bool = False) -> Any:
                return tuple(
                    bound_batch_response(r, engine_ranks=engine_ranks) for r in await handler(body)
                )

            return batch

        async def run(body: Any, request: Request) -> Any:
            return await handler(body)

        return run

    for name, handler in operations.items():
        setattr(reads, name, operation(name, handler))

    app = FastAPI()
    register(app, cast(Reads, reads))

    @app.middleware("http")
    async def scoped(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.received = asyncio.get_running_loop().time()
        with validation_settings(settings):
            return await call_next(request)

    async def ready() -> Health:
        return Health(version="test", build_id="fixture", pid=1, policy_hash=settings.policy_hash)

    def local_http(self: client.ServiceClient) -> None:
        self._http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )

    monkeypatch.setattr(client, "ensure_running", ready)
    monkeypatch.setattr(client.ServiceClient, "__init__", local_http)
