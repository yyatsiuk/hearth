"""Bulk default permits eight isolated pages and keeps the ninth queued."""

import asyncio

import pytest

from hearth.engine.browser.driver import ChromeManager

pytestmark = pytest.mark.browser


async def test_default_browser_capacity_supports_eight_bounded_pages() -> None:
    ready = asyncio.Event()
    release = asyncio.Event()
    active = 0
    peak = 0
    reached = False
    manager = ChromeManager()

    async def hold_page() -> None:
        nonlocal active, peak
        async with manager.page():
            active += 1
            peak = max(peak, active)
            if active == 8:
                ready.set()
            try:
                await release.wait()
            finally:
                active -= 1

    tasks = [asyncio.create_task(hold_page()) for _ in range(9)]
    try:
        try:
            await asyncio.wait_for(ready.wait(), timeout=12)
            reached = True
            await asyncio.sleep(0.1)
        except TimeoutError:
            reached = False
    finally:
        release.set()
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await manager.close()
    assert reached, "Default browser pool cannot admit eight bulk pages together"
    assert peak == 8, "The ninth page must wait for a free browser slot"
