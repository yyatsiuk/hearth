"""Browser ownership must follow the whole operation, including queued work."""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psutil
import pytest
from playwright.async_api import Browser, BrowserContext, CDPSession, Error, Page

from hearth.config import BrowserSettings
from hearth.engine.browser import driver as browser_module
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.router import Engine
from hearth.system.spawn import python_environment, python_executable

# These tests are about the close itself, so Chrome quits when the last operation ends.
# The default keeps it for a while; the last three tests cover that.
AT_ONCE = BrowserSettings(idle_close_s=0)
HEADLESS_AT_ONCE = BrowserSettings(mode="headless", idle_close_s=0)


async def test_browser_closes_after_last_operation_even_on_cancellation(monkeypatch) -> None:
    manager = ChromeManager(AT_ONCE)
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
    await asyncio.wait_for(started.wait(), timeout=10)
    async with manager.operation():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not closed.is_set()
    assert closed.is_set()


async def test_queued_page_keeps_browser_alive_until_its_completion(monkeypatch) -> None:
    manager = ChromeManager(AT_ONCE, slots=asyncio.Semaphore(1))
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
    manager = ChromeManager(AT_ONCE)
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
    manager = ChromeManager(AT_ONCE)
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
    manager = ChromeManager(AT_ONCE)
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
        python_executable(),
        "-c",
        "import time; time.sleep(60)",
        f"--user-data-dir={profile}",
        env={**os.environ, **python_environment()},
    )
    # Windows looks for the owned browser among programs with a browser's name.
    named = BrowserSettings(idle_close_s=0, chrome_app=Path(python_executable()))
    manager = ChromeManager(named)
    manager._profile, manager._process = profile, psutil.Process(proc.pid)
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
    manager = ChromeManager(AT_ONCE)
    closed = asyncio.Event()
    unblock = asyncio.Event()
    context = SimpleNamespace(new_page=AsyncMock(), close=AsyncMock(side_effect=unblock.wait))
    session = SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
    manager._browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=session),
        new_context=AsyncMock(return_value=context),
    )
    context.browser = manager._browser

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
    manager = ChromeManager(HEADLESS_AT_ONCE)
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


async def test_a_driver_still_starting_when_its_read_is_cancelled_is_stopped(monkeypatch) -> None:
    starting, started = asyncio.Event(), asyncio.Event()
    driver = SimpleNamespace(stop=AsyncMock())

    async def start() -> SimpleNamespace:
        starting.set()  # its process runs from here on
        await started.wait()
        return driver

    monkeypatch.setattr(browser_module, "reap_orphans", AsyncMock())
    monkeypatch.setattr(browser_module, "async_playwright", lambda: SimpleNamespace(start=start))
    manager = ChromeManager(HEADLESS_AT_ONCE)

    async def operation() -> None:
        async with manager.page():
            pass

    task = asyncio.create_task(operation())
    await asyncio.wait_for(starting.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    started.set()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    await manager.close()
    driver.stop.assert_awaited_once()


async def test_cancelled_headless_launch_stops_owned_driver() -> None:
    manager = ChromeManager(HEADLESS_AT_ONCE)
    started = asyncio.Event()

    async def launch(**kwargs: object) -> None:
        started.set()
        await asyncio.Event().wait()

    # Windows compares an installed Chrome with Playwright's own before the launch.
    chromium = SimpleNamespace(launch=launch, executable_path="missing")
    driver = SimpleNamespace(chromium=chromium, stop=AsyncMock())
    manager._playwright = driver

    async def operation() -> None:
        async with manager.page():
            pass

    task = asyncio.create_task(operation())
    await asyncio.wait_for(started.wait(), 5)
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


@pytest.mark.parametrize("cancel", [False, True])
async def test_partial_fetch_setup_detaches_sessions(cancel: bool) -> None:
    reached = asyncio.Event()

    async def send(method: str, params: object = None) -> dict:
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "frame"}}}
        if method == "Target.getTargetInfo":
            return {"targetInfo": {"browserContextId": "context"}}
        if method == "Fetch.enable":
            reached.set()
            if cancel:
                await asyncio.Future()
            raise Error("Fetch.enable failed")
        return {}

    page_session, browser_session = Mock(spec=CDPSession), Mock(spec=CDPSession)
    page_session.send.side_effect = send
    page = Mock(spec=Page)
    page.context = Mock(spec=BrowserContext)
    page.context.new_cdp_session.return_value = page_session
    page.context.browser = Mock(spec=Browser)
    page.context.browser.new_browser_cdp_session.return_value = browser_session
    fetch = BrowserFetch(page, SimpleNamespace(), "https://example-forum.com")

    async def read() -> None:
        async with fetch:
            pytest.fail("Setup failed before entering the read")

    task = asyncio.create_task(read())
    await asyncio.wait_for(reached.wait(), 10)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else Error):
        await task
    browser_session.detach.assert_awaited_once()
    page_session.detach.assert_awaited_once()
    page.context.close.assert_awaited_once()


async def test_fetch_detaches_sessions_even_when_target_cleanup_fails() -> None:
    fetch = BrowserFetch(
        SimpleNamespace(context=SimpleNamespace(close=AsyncMock())),
        SimpleNamespace(),
        "https://example-forum.com",
    )
    fetch._targets.close = AsyncMock(side_effect=RuntimeError("target cleanup failed"))
    fetch.session, fetch._browser_session = Mock(spec=CDPSession), Mock(spec=CDPSession)

    with pytest.raises(RuntimeError, match="target cleanup failed"):
        await fetch.__aexit__()
    fetch._browser_session.detach.assert_awaited_once()
    fetch.session.detach.assert_awaited_once()


@pytest.mark.parametrize("delay", ["none", "opening", "detach"])
async def test_cancelled_browser_attachment_detaches_even_after_read_returns(
    monkeypatch: pytest.MonkeyPatch, delay: str
) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05)
    attached, deliver, detached = asyncio.Event(), asyncio.Event(), asyncio.Event()
    browser_session = Mock(spec=CDPSession)
    finish_detach = asyncio.Event()

    async def detach() -> None:
        if delay == "detach":
            await finish_detach.wait()
        detached.set()

    browser_session.detach.side_effect = detach

    async def open_session() -> CDPSession:
        attached.set()  # Chrome has created the session, but its handle is still in transit.
        await deliver.wait()
        return browser_session

    page = Mock(spec=Page)
    page.context = Mock(spec=BrowserContext)
    page.context.new_cdp_session.return_value.send.return_value = {
        "frameTree": {"frame": {"id": "f"}}
    }
    page.context.browser = Mock(spec=Browser)
    page.context.browser.new_browser_cdp_session.side_effect = open_session
    abort = AsyncMock(return_value=True)
    fetch = BrowserFetch(page, SimpleNamespace(), "https://example-forum.com", abort=abort)

    task = asyncio.create_task(fetch.__aenter__())
    try:
        await asyncio.wait_for(attached.wait(), 10)
        task.cancel()
        if delay != "opening":
            deliver.set()
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done and task.cancelled()
        abort.assert_not_awaited()
        if delay == "opening":
            browser_session.detach.assert_not_awaited()
            deliver.set()
        if delay == "detach":
            assert not detached.is_set()
            finish_detach.set()
        await asyncio.wait_for(detached.wait(), 10)
        browser_session.detach.assert_awaited_once()
    finally:
        finish_detach.set()
        deliver.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("outcome", ["unresolved", "shutdown-error", "late-exception"])
async def test_engine_accounts_for_late_attachment_at_shutdown(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, outcome: str
) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.02)
    deliver = asyncio.Event()

    async def open_session() -> CDPSession:
        try:
            await deliver.wait()
        except asyncio.CancelledError:
            if outcome == "shutdown-error":
                raise Error("fixture driver closed") from None
            raise
        raise Error("fixture attachment failed")

    opening = asyncio.create_task(open_session())
    async with Engine() as engine:
        await engine._attachments.discard(opening)
        assert not opening.done()
        if outcome == "late-exception":
            deliver.set()
            await asyncio.wait({opening})  # Leave consuming its exception to the continuation.

    await engine._attachments.close()
    if outcome == "late-exception":
        assert "fixture attachment failed" in caplog.text
        assert "still unresolved" not in caplog.text
    else:
        assert opening.done()
        assert caplog.messages == ["CDP attachment still unresolved at engine shutdown"]


async def test_cancelling_attachment_drain_still_closes_browsers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.02)
    stopping = asyncio.Event()

    async def open_session() -> CDPSession:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            stopping.set()
            await asyncio.Future()
            raise

    engine = Engine()
    comparisons_close = AsyncMock(wraps=engine.http_first.close)
    monkeypatch.setattr(engine.http_first, "close", comparisons_close)
    public_close = AsyncMock(wraps=engine.browser.close)
    monkeypatch.setattr(engine.browser, "close", public_close)
    opening = asyncio.create_task(open_session())
    await engine._attachments.discard(opening)
    close = asyncio.create_task(engine.close())
    try:
        await asyncio.wait_for(stopping.wait(), 10)
        comparisons_close.assert_awaited_once()
        public_close.assert_not_awaited()
        close.cancel()
        with pytest.raises(asyncio.CancelledError):
            await close
        public_close.assert_awaited_once()
        done, _ = await asyncio.wait({opening}, timeout=1)
        assert opening in done
    finally:
        opening.cancel()
        await asyncio.gather(opening, return_exceptions=True)


async def test_abort_quarantines_manager_when_headless_driver_stop_stalls(monkeypatch) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.05)
    manager = ChromeManager(HEADLESS_AT_ONCE)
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


def _kept_browser(manager: ChromeManager) -> asyncio.Event:
    closed = asyncio.Event()
    session = SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
    manager._browser = SimpleNamespace(
        is_connected=lambda: not closed.is_set(),
        new_browser_cdp_session=AsyncMock(return_value=session),
    )
    return closed


async def test_default_keeps_browser_for_the_next_operation_until_manager_close() -> None:
    manager = ChromeManager()
    closed = _kept_browser(manager)

    async with manager.operation():
        pass
    waiting = manager._idle_task
    assert waiting is not None and not closed.is_set()

    async with manager.operation():
        assert manager._idle_task is None
    await asyncio.sleep(0)
    assert waiting.cancelled() and not closed.is_set()

    await manager.close()
    assert closed.is_set() and manager._idle_task is None


async def test_kept_browser_closes_once_the_idle_time_passes() -> None:
    # A wait this short is not a valid setting; it keeps the test fast.
    manager = ChromeManager(BrowserSettings().model_copy(update={"idle_close_s": 0.02}))
    closed = _kept_browser(manager)

    async with manager.operation():
        pass
    waiting = manager._idle_task
    assert waiting is not None and not closed.is_set()
    await asyncio.wait_for(waiting, timeout=1)
    assert closed.is_set() and manager._idle_task is None


async def test_operation_begun_during_the_idle_time_keeps_the_browser() -> None:
    manager = ChromeManager(BrowserSettings().model_copy(update={"idle_close_s": 0.02}))
    closed = _kept_browser(manager)

    async with manager.operation():
        pass
    async with manager.operation():
        await asyncio.sleep(0.06)
        assert not closed.is_set()
    await asyncio.wait_for(closed.wait(), timeout=10)


async def test_old_context_timeout_cannot_close_a_replacement_browser(monkeypatch) -> None:
    monkeypatch.setattr(browser_module, "_CLOSE_TIMEOUT_S", 0.02)
    manager = ChromeManager(AT_ONCE)
    old_closed = asyncio.Event()
    new_closed = asyncio.Event()

    def make_browser(closed):
        browser = SimpleNamespace(
            is_connected=lambda: not closed.is_set(),
            new_browser_cdp_session=AsyncMock(
                return_value=SimpleNamespace(send=AsyncMock(side_effect=lambda *_: closed.set()))
            ),
        )
        context = SimpleNamespace(
            browser=browser,
            new_page=AsyncMock(),
            close=AsyncMock(side_effect=asyncio.Event().wait),
        )
        browser.new_context = AsyncMock(return_value=context)
        return browser

    old, new = make_browser(old_closed), make_browser(new_closed)
    new.new_context.return_value.close = AsyncMock()
    monkeypatch.setattr(manager, "_launch", AsyncMock(side_effect=[old, new]))
    async with manager.page():
        # The first failing member of a batch stops the old browser. A retry acquires
        # the replacement before the old sibling finishes timing out its context close.
        assert await manager.abort()
        assert old_closed.is_set()
        retry_entered, retry_release = asyncio.Event(), asyncio.Event()

        async def retry():
            async with manager.page():
                retry_entered.set()
                await retry_release.wait()
                assert not new_closed.is_set()

        task = asyncio.create_task(retry())
        await asyncio.wait_for(retry_entered.wait(), 10)
    retry_release.set()
    await task
