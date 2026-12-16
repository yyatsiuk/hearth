"""An event loop whose clock jumps to its next timer instead of waiting for it.

A test of deadlines then takes no real time and has one outcome on every machine, however
slow. It suits code that measures time on the loop's clock alone and starts no threads.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest


@pytest.fixture
async def jumping_clock(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    loop: Any = asyncio.get_running_loop()
    now = loop.time()
    wait = loop._selector.select  # the selector, or the proactor on Windows

    def jump(timeout: float | None = None) -> Any:
        nonlocal now
        if not timeout:  # something is ready, or no timer is set
            return wait(timeout)
        events = wait(0)
        if not events:
            now += timeout
        return events

    monkeypatch.setattr(loop, "time", lambda: now)
    monkeypatch.setattr(loop._selector, "select", jump)
    yield
    monkeypatch.undo()


def clock() -> float:
    """The running loop's time: what a test measures with."""
    return asyncio.get_running_loop().time()


def elapsed(since: float) -> float:
    return round(clock() - since, 6)  # 0.3 s of added timers is not always 0.3 as a float
