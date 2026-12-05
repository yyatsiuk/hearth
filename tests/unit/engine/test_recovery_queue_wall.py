"""A busy recovery browser leaves time to reply and cannot start after the read wall."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hearth.engine.challenge import controller
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.unit.engine.test_single_queue_budget import Clock
from tests.unit.test_one_budget import URL, Walled


@pytest.mark.parametrize("elapsed", [108, 120], ids=["reserve", "wall"])
async def test_recovery_wait_ends_inside_the_single_read_wall(
    monkeypatch: pytest.MonkeyPatch, elapsed: int
) -> None:
    clock = Clock(monkeypatch)
    monkeypatch.setattr(controller, "time", SimpleNamespace(monotonic=lambda: clock.now))
    launch = AsyncMock(side_effect=AssertionError("late recovery started"))
    monkeypatch.setattr(controller, "read_with_artifact", launch)
    queued = asyncio.Event()
    async with Walled(cache=NullCache(), gate=SchemeGate(), unlock_available=False) as engine:
        processes = engine._recovery.processes
        acquire = processes.acquire
        async with processes, processes:

            async def join() -> bool:
                queued.set()
                return await acquire()

            monkeypatch.setattr(processes, "acquire", join)
            task = asyncio.create_task(
                engine.scrape(URL, ScrapeOptions(browser_recovery=True, fallback=False))
            )
            await queued.wait()
            clock.now += elapsed
            # Give the due timers and the read's asynchronous cleanup their turns.
            for _ in range(20):
                await asyncio.sleep(0)
            returned_while_busy = task.done()
        document = await task
    assert returned_while_busy
    launch.assert_not_awaited()
    assert document.block
    if elapsed == 120:
        assert document.block.kind == "timeout"
    else:
        # With 10 s for an attempt and 2 s for closing, the controller can still reply.
        assert document.block.kind == "cloudflare_challenge"
        assert "browser_recovery_skipped_deadline" in document.diagnostics.warnings
