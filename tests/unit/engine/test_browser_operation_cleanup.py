"""Browser ownership must follow the whole operation, including queued work."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error

from hearth.config import BrowserSettings
from hearth.engine import browser as browser_module
from hearth.engine.browser import ChromeManager
from hearth.engine.browser_fetch import BrowserFetch


async def test_browser_closes_after_last_operation_even_on_cancellation(monkeypatch) -> None:
    manager = ChromeManager()
    closed = asyncio.Event()
    session = SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
    browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=session),
        new_context=AsyncMock(
            return_value=SimpleNamespace(new_page=AsyncMock(), close=AsyncMock())
        ),
    )
    monkeypatch.setattr(manager, "_launch", AsyncMock(return_value=browser))
    started = asyncio.Event()
    finish = asyncio.Event()

    async def operation() -> None:
        async with manager.operation(), manager.page():
            started.set()
            await finish.wait()

    task = asyncio.create_task(operation())
    await asyncio.wait_for(started.wait(), timeout=1)
    async with manager.operation():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not closed.is_set()
    assert closed.is_set()


async def test_queued_page_keeps_browser_alive_until_its_completion(monkeypatch) -> None:
    manager = ChromeManager(slots=asyncio.Semaphore(1))
    closed = asyncio.Event()
    session = SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
    browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=session),
        new_context=AsyncMock(
            return_value=SimpleNamespace(new_page=AsyncMock(), close=AsyncMock())
        ),
    )
    monkeypatch.setattr(manager, "_launch", AsyncMock(return_value=browser))
    queued = asyncio.Event()

    async def second() -> None:
        queued.set()
        async with manager.page():
            assert not closed.is_set()

    async with manager.page():
        task = asyncio.create_task(second())
        await queued.wait()
        await asyncio.sleep(0)
    await task
    assert closed.is_set()


async def test_cancellation_while_waiting_for_release_does_not_leak_browser() -> None:
    manager = ChromeManager()
    closed = asyncio.Event()
    session = SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
    manager._browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=session),
    )
    started, finish = asyncio.Event(), asyncio.Event()

    async def operation() -> None:
        async with manager.operation():
            started.set()
            await finish.wait()

    task = asyncio.create_task(operation())
    await started.wait()
    async with manager._lock:
        finish.set()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    async with manager.operation():
        pass
    assert closed.is_set()


async def test_cancellation_during_shutdown_waits_until_browser_is_closed() -> None:
    manager = ChromeManager()
    closing, finish, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def send(*args: object) -> None:
        closing.set()
        await finish.wait()
        closed.set()

    manager._browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=SimpleNamespace(send=send)),
    )

    async def operation() -> None:
        async with manager.operation():
            pass

    task = asyncio.create_task(operation())
    await closing.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    finish.set()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert closed.is_set()


async def test_operation_closes_browser_and_manager_close_stops_driver() -> None:
    manager = ChromeManager()
    closed = asyncio.Event()
    session = SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
    driver = SimpleNamespace(stop=AsyncMock())
    manager._playwright = driver
    manager._browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=session),
    )

    async with manager.operation():
        pass
    assert closed.is_set()
    assert driver.stop.await_count == 0

    await manager.close()
    assert driver.stop.await_count == 1


@pytest.mark.parametrize("stall_session", [False, True])
async def test_stalled_browser_close_terminates_only_verified_owned_process(
    tmp_path, monkeypatch, stall_session: bool
) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05, raising=False)
    profile = tmp_path / "hearth-owned"
    profile.mkdir()
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={profile}"
    )
    manager = ChromeManager()
    manager._profile, manager._pid = profile, proc.pid
    entered, unblock = asyncio.Event(), asyncio.Event()

    async def stall(*args: object) -> None:
        entered.set()
        await unblock.wait()

    manager._browser = SimpleNamespace(
        is_connected=lambda: True,
        new_browser_cdp_session=AsyncMock(
            side_effect=stall if stall_session else None,
            return_value=SimpleNamespace(send=stall),
        ),
    )

    async def operation() -> None:
        async with manager.operation():
            pass

    task = asyncio.create_task(operation())
    try:
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=2)
        assert task in done
        assert task.cancelled()
        await asyncio.wait_for(proc.wait(), 2)
        assert not profile.exists()
        async with manager.operation():
            pass
    finally:
        unblock.set()
        await asyncio.gather(task, return_exceptions=True)
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


async def test_stalled_context_close_does_not_block_operation(monkeypatch) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05, raising=False)
    manager = ChromeManager()
    closed = asyncio.Event()
    unblock = asyncio.Event()
    context = SimpleNamespace(new_page=AsyncMock(), close=AsyncMock(side_effect=unblock.wait))
    session = SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
    manager._browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=session),
        new_context=AsyncMock(return_value=context),
    )

    async def operation() -> None:
        async with manager.page():
            pass

    task = asyncio.create_task(operation())
    try:
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done
        assert closed.is_set()
    finally:
        unblock.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("close_fails", [False, True])
async def test_headless_stalled_cdp_also_bounds_browser_and_driver_stop(
    monkeypatch, caplog, close_fails: bool
) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05)
    manager = ChromeManager(BrowserSettings(mode="headless"))
    wait = asyncio.Event().wait
    manager._playwright = SimpleNamespace(stop=AsyncMock(side_effect=wait))
    manager._browser = SimpleNamespace(
        is_connected=lambda: True,
        new_browser_cdp_session=AsyncMock(side_effect=wait),
        close=AsyncMock(side_effect=Error("disconnected") if close_fails else wait),
    )
    async with manager.operation():
        pass
    assert "Timed out closing Playwright driver" in caplog.text
    async with manager.operation():
        pass


async def test_cancelled_headless_launch_stops_owned_driver() -> None:
    manager = ChromeManager(BrowserSettings(mode="headless"))
    started = asyncio.Event()

    async def launch(**kwargs: object) -> None:
        started.set()
        await asyncio.Event().wait()

    driver = SimpleNamespace(chromium=SimpleNamespace(launch=launch), stop=AsyncMock())
    manager._playwright = driver

    async def operation() -> None:
        async with manager.page():
            pass

    task = asyncio.create_task(operation())
    await started.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert driver.stop.await_count == 1


@pytest.mark.parametrize("aborted", [False, True])
async def test_stalled_fetch_context_retains_host_lease_until_browser_stops(
    monkeypatch, aborted: bool
) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05)
    active = True

    class Lease:
        async def __aexit__(self, *args: object) -> None:
            nonlocal active
            active = False

    async def abort() -> bool:
        assert active
        return aborted

    page = SimpleNamespace(
        context=SimpleNamespace(close=AsyncMock(side_effect=asyncio.Event().wait))
    )
    reader = BrowserFetch(page, SimpleNamespace(), "https://example-forum.com", abort=abort)
    reader._lease = Lease()
    await reader.__aexit__()
    assert active is not aborted


async def test_abort_quarantines_manager_when_headless_driver_stop_stalls(monkeypatch) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05)
    manager = ChromeManager(BrowserSettings(mode="headless"))
    manager._playwright = SimpleNamespace(stop=AsyncMock(side_effect=asyncio.Event().wait))
    manager._browser = SimpleNamespace(
        is_connected=lambda: True,
        new_browser_cdp_session=AsyncMock(return_value=SimpleNamespace(send=AsyncMock())),
    )
    monkeypatch.setattr(
        manager, "_launch", AsyncMock(side_effect=AssertionError("must not launch"))
    )
    assert not await manager.abort()
    with pytest.raises(RuntimeError, match="cleanup could not be verified"):
        async with manager.page():
            pass


async def test_fetch_releases_host_when_other_cleanup_stalls(monkeypatch) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05)
    released = asyncio.Event()

    class Lease:
        async def __aexit__(self, *args: object) -> None:
            released.set()

    page = SimpleNamespace(context=SimpleNamespace(close=AsyncMock()))
    reader = BrowserFetch(page, SimpleNamespace(), "https://example-forum.com")
    reader._lease = Lease()
    reader._targets.close = AsyncMock(side_effect=asyncio.Event().wait)
    reader.session = SimpleNamespace(detach=AsyncMock(side_effect=asyncio.Event().wait))
    await asyncio.wait_for(reader.__aexit__(), timeout=1)
    assert released.is_set()
