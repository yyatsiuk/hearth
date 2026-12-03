"""Navigation errors interrupt reads and teardown retains its own time reserve."""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import ClassVar

import pytest

from hearth.config import Settings
from hearth.engine.browser_recovery import reader
from hearth.models import ScrapeOptions
from hearth.reading.request_budget import RequestBudget, current_budget


async def test_zero_delay_navigation_stops_when_guard_fails() -> None:
    guard = SimpleNamespace(failure=None, phase="", failed=asyncio.Event())

    async def command(*args):
        guard.failure = RuntimeError("guard refused pending navigation")
        guard.failed.set()
        await asyncio.Future()

    guard.command = command
    with pytest.raises(RuntimeError, match="guard refused"):
        await asyncio.wait_for(
            reader.inspect_later(
                None,
                guard,
                "https://example-forum.com",
                Settings(),
                0,
                time.monotonic() + 10,
                ScrapeOptions(),
            ),
            0.2,
        )


async def test_timeout_teardown_uses_outer_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    cleanup_budgets = []

    class Bridge:
        failure = None
        proxy: ClassVar[dict[str, str]] = {
            "server": "fixture",
            "username": "test",
            "password": "test",
        }

        def __init__(self, gate):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            cleanup_budgets.append(current_budget.get())

    @asynccontextmanager
    async def browser(*args, **kwargs):
        try:
            yield None
        finally:
            cleanup_budgets.append(current_budget.get())

    class Guard:
        failure = None
        phase = "capture"
        rate_limited = False
        response = None
        retry_after = ""
        main_statuses: ClassVar[list[int]] = []
        settle_restarts = 0
        proxy = Bridge.proxy

        def __init__(self, *args):
            pass

        async def events(self):
            await asyncio.Future()

        async def install(self):
            pass

        async def close(self):
            pass

    async def inspect(*args):
        await asyncio.sleep(10)

    async def admit(url):
        return SimpleNamespace(allowed=True, retry_on_block=True)

    monkeypatch.setattr(reader, "ProxyBridge", Bridge)
    monkeypatch.setattr(reader, "open_recovery_browser", browser)
    monkeypatch.setattr(reader, "NetworkGuard", Guard)
    monkeypatch.setattr(reader, "inspect_later", inspect)
    async with RequestBudget(2, exclude_queue=False) as outer:
        result = await reader.read_with_artifact(
            "https://example-forum.com",
            budget_s=0.02,
            settings=Settings(),
            gate=SimpleNamespace(allows=admit),
            options=ScrapeOptions(),
        )
        assert cleanup_budgets == [outer, outer]
    assert result.document.status == "error" and result.document.error == "TimeoutError"
