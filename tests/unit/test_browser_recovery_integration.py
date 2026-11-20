"""Recovery acceptance and ordering through the real controller and router."""

import asyncio
import time
from datetime import UTC, datetime

import pytest

from hearth.config import Settings
from hearth.engine.browser_recovery import controller
from hearth.engine.router import Engine, ScrapeResult
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.policy import PolicyGate
from hearth.request_budget import RequestBudget
from hearth.request_context import request_scope
from tests.unit.test_fallback_policy import public_dns

URL = "https://example-forum.com/article"


def wall() -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status="blocked",
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="fixture", suggestion="Wait"),
    )


async def test_thin_recovery_retains_original_wall(monkeypatch: pytest.MonkeyPatch) -> None:
    original = wall()

    async def read(*args, **kwargs):
        return controller.RecoveryRead(
            original.model_copy(
                update={
                    "status": "ok",
                    "block": None,
                    "markdown": "",
                    "tier": "browser_recovery",
                    "diagnostics": Diagnostics(warnings=("thin_content",)),
                }
            )
        )

    monkeypatch.setattr(controller, "read_with_artifact", read)
    settings = Settings()
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(2)
    )
    result = await recovery.recover(
        original, ScrapeOptions(browser_recovery=True), time.monotonic() + 75
    )
    assert result is not None and result.retained_original
    assert result.document.status == "blocked" and result.document.block == original.block


@pytest.mark.parametrize(
    "markdown",
    [
        "\n".join(str(i) for i in range(90)),
        "Document pages\n" + "\n".join(f"[{i}](https://example.org/pages/{i})" for i in range(90)),
    ],
    ids=["numbers", "linked-page-index"],
)
async def test_page_index_keeps_wall_and_is_never_reused(monkeypatch, markdown):
    original = wall()
    junk = original.model_copy(
        update={"status": "ok", "block": None, "markdown": markdown, "tier": "browser_recovery"}
    )

    async def read(*args, **kwargs):
        return controller.RecoveryRead(junk)

    monkeypatch.setattr(controller, "read_with_artifact", read)
    settings = Settings()
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(1)
    )
    options = ScrapeOptions(browser_recovery=True)
    result = await recovery.recover(original, options, time.monotonic() + 75)
    assert result is not None and result.retained_original
    assert result.document.block == original.block and result.document.markdown == ""
    assert not await recovery.can_reuse(junk, options)


@pytest.mark.parametrize("job", ["crawl", "batch", "eval"])
def test_config_does_not_enable_automatic_bulk_retries(job: str) -> None:
    settings = Settings(browser_recovery={"enabled": True})
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(2)
    )
    with request_scope(job):
        assert not recovery.enabled(ScrapeOptions())


async def test_browser_recovery_precedes_copy_and_thin_can_fall_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    class Reader(Engine):
        async def _ladder(self, *args, **kwargs):
            calls.append("ordinary")
            return ScrapeResult(wall())

        async def _recover(self, url, options, deadline, failed):
            calls.append("copy")
            assert failed.document.status == "blocked"
            return failed

    async def read(*args, **kwargs):
        calls.append("browser recovery")
        return controller.RecoveryRead(
            wall().model_copy(
                update={
                    "status": "ok",
                    "block": None,
                    "markdown": "shell",
                    "diagnostics": Diagnostics(warnings=("thin_content",)),
                }
            )
        )

    monkeypatch.setattr(controller, "read_with_artifact", read)
    settings = Settings()
    async with Reader(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
        result = await engine.scrape(URL, ScrapeOptions(fresh=True, browser_recovery=True))
    assert result.status == "blocked"
    assert calls == ["ordinary", "browser recovery", "copy"]


async def test_recovery_process_cap_and_cancelled_waiter_release_capacity(monkeypatch):
    settings = Settings()
    slots = asyncio.Semaphore(4)
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), slots
    )
    started = asyncio.Queue()
    release = asyncio.Event()

    async def read(*args, **kwargs):
        started.put_nowait(True)
        await release.wait()
        return controller.RecoveryRead(wall())

    monkeypatch.setattr(controller, "read_with_artifact", read)
    tasks = [
        asyncio.create_task(
            recovery.recover(wall(), ScrapeOptions(browser_recovery=True), time.monotonic() + 75)
        )
        for _ in range(3)
    ]
    try:
        await asyncio.wait_for(started.get(), 1)
        await asyncio.wait_for(started.get(), 1)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(started.get(), 0.05)
        tasks[2].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[2]
        release.set()
        await asyncio.gather(*tasks[:2])
        assert slots._value == 4 and recovery.processes._value == 2
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_busy_recovery_keeps_wall_before_caller_deadline():
    settings = Settings(browser_recovery={"timeout_s": 5})
    recovery = controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(1)
    )
    recovery.processes = asyncio.Semaphore(0)
    started = time.monotonic()
    async with RequestBudget(7.1, exclude_queue=False, ceiling_s=7.1) as budget:
        result = await recovery.recover(
            wall(), ScrapeOptions(browser_recovery=True, timeout_s=7.1), budget.deadline
        )
    assert result is not None and result.retained_original
    assert result.document.status == "blocked"
    assert "browser_recovery_skipped_deadline" in result.document.diagnostics.warnings
    assert time.monotonic() - started < 1
