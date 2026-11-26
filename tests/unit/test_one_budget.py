"""One budget: every tier and recovery of a read runs inside its deadline.

docs/DESIGN.md section 5, One budget. On 2026-11-26 a FlightAware read took 70 s: browser
recovery added 43 s past the 30 s deadline. A recovery now gets what is left; one that
cannot finish there is not started, and the reply says which were not tried.
"""

import asyncio
import time
from datetime import UTC, datetime

import pytest

from hearth.config import Settings
from hearth.engine.browser_recovery import controller
from hearth.engine.router import Engine, ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output import render_document
from hearth.policy import PolicyGate
from hearth.request_budget import RequestBudget
from tests.unit.test_fallback_policy import public_dns

URL = "https://example-forum.com/article"


def wall(url: str = URL) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="blocked",
        http_status=403,
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind="cloudflare_challenge", evidence="challenge", suggestion="x"),
    )


def failed_attempt(url: str = URL) -> Document:
    return Document(
        url=url, final_url=url, status="error", fetched_at=datetime.now(UTC), error="RuntimeError"
    )


def recovery(settings: Settings) -> controller.BrowserRecovery:
    return controller.BrowserRecovery(
        settings, PolicyGate(settings, resolver=public_dns), asyncio.Semaphore(1)
    )


async def test_recovery_gets_the_time_left_and_never_moves_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limits: list[float] = []

    async def read(url, *, budget_s, settings, gate, options):  # type: ignore[no-untyped-def]
        limits.append(budget_s)
        return controller.RecoveryRead(failed_attempt(url))

    monkeypatch.setattr(controller, "read_with_artifact", read)
    async with RequestBudget(30, exclude_queue=False, ceiling_s=120) as budget:
        before = budget.deadline
        left = before - time.monotonic()
        result = await recovery(Settings()).recover(
            wall(), ScrapeOptions(browser_recovery=True), budget.deadline
        )
        assert budget.deadline == before
    assert result is not None and result.retained_original
    assert len(limits) == 1
    assert left - controller.FRESH_RESERVE_S - 0.1 <= limits[0] <= left - controller.FRESH_RESERVE_S


@pytest.mark.parametrize("timeout_s", [None, 11.0])
async def test_recovery_that_cannot_finish_is_not_started(
    monkeypatch: pytest.MonkeyPatch, timeout_s: float | None
) -> None:
    async def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("an attempt without the time to finish must not launch Chrome")

    monkeypatch.setattr(controller, "read_with_artifact", unexpected)
    # 11 s left, less the 2 s for closing Chrome, is under the 10 s an attempt needs.
    async with RequestBudget(11, exclude_queue=False, ceiling_s=timeout_s or 120) as budget:
        result = await recovery(Settings()).recover(
            wall(), ScrapeOptions(browser_recovery=True, timeout_s=timeout_s), budget.deadline
        )
        assert budget.deadline - time.monotonic() > 10.5  # nothing was waited for
    assert result is not None and result.retained_original
    assert "browser_recovery_skipped_deadline" in result.document.diagnostics.warnings


class Walled(Engine):
    """The public reader meets a check at once; the copy routes would ask an archive."""

    async def _ladder(self, url, options, deadline, retry_on_block):  # type: ignore[no-untyped-def]
        return ScrapeResult(wall(url))


async def test_a_whole_read_ends_inside_its_deadline_and_names_what_was_not_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The ordinary default deadline, shortened so the real clock stays small.
    monkeypatch.setattr(ScrapeOptions, "budget_s", property(lambda self: 3.0))
    monkeypatch.setattr(controller, "MIN_ATTEMPT_S", 0.5)
    attempts: list[float] = []

    async def hangs(url, *, budget_s, settings, gate, options):  # type: ignore[no-untyped-def]
        # An attempt that never finishes on its own: it is ended at its own limit.
        attempts.append(budget_s)
        try:
            async with RequestBudget(budget_s, exclude_queue=False):
                await asyncio.sleep(budget_s + 5)
        except TimeoutError:
            pass  # read_with_artifact reports a timed-out attempt as a failed reading
        return controller.RecoveryRead(failed_attempt(url))

    monkeypatch.setattr(controller, "read_with_artifact", hangs)
    settings = Settings(
        browser_recovery={"timeout_s": 5}, recovery={"min_time_s": 2.0, "archive": True}
    )
    async with Walled(settings, gate=PolicyGate(settings, resolver=public_dns)) as engine:
        engine.unlock_available = False
        started = time.monotonic()
        document = await engine.scrape(URL, ScrapeOptions(fresh=True))
        took = time.monotonic() - started
    assert took < 3.0 + 0.3, took
    assert attempts and attempts[0] <= 3.0 - controller.FRESH_RESERVE_S
    assert document.status == "blocked" and document.block
    assert document.block.kind == "cloudflare_challenge"
    assert "copy_skipped_deadline" in document.diagnostics.warnings
    assert "Not tried in the time left: an open or archived copy." in render_document(document)
