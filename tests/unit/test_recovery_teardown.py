"""A recovery attempt is closed inside the read's budget (docs/DESIGN.md 5, One budget)."""

import asyncio
import time
from contextlib import AsyncExitStack

import pytest

from hearth.engine.browser_recovery.teardown import close_within


def stack_with(close: asyncio.Event, closed: list[str]) -> AsyncExitStack:
    """A stack whose one resource closes only when `close` is set, and says so."""
    stack = AsyncExitStack()

    async def chrome() -> None:
        await close.wait()
        closed.append("chrome")

    stack.push_async_callback(chrome)
    return stack


async def test_a_close_in_time_is_waited_for() -> None:
    close, closed = asyncio.Event(), []
    close.set()
    await close_within(stack_with(close, closed), 1.0)
    assert closed == ["chrome"]


async def test_a_close_that_fails_in_time_reports_its_error() -> None:
    stack = AsyncExitStack()

    async def broken() -> None:
        raise RuntimeError("Recovery Chrome cleanup could not be verified")

    stack.push_async_callback(broken)
    with pytest.raises(RuntimeError, match="could not be verified"):
        await close_within(stack, 1.0)


async def test_a_late_close_goes_on_in_the_background_and_still_finishes() -> None:
    close, closed = asyncio.Event(), []
    started = time.monotonic()
    await close_within(stack_with(close, closed), 0.2)
    assert 0.2 <= time.monotonic() - started < 0.5
    assert closed == []  # the reading is returned while Chrome is still closing
    close.set()
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert closed == ["chrome"]  # never cancelled: the process and profile are cleaned up


async def test_a_cancelled_reader_leaves_the_close_running() -> None:
    close, closed = asyncio.Event(), []
    waiting = asyncio.create_task(close_within(stack_with(close, closed), 5.0))
    await asyncio.sleep(0.05)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    close.set()
    for _ in range(20):
        await asyncio.sleep(0.01)
    assert closed == ["chrome"]
