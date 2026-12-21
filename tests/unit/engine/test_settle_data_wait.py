"""Settling says whether it ended while an empty result still waited for the page's data."""

import time
from typing import Any

from hearth.config import SettleSettings
from hearth.engine.browser.settle import _quiesce

SETTINGS = SettleSettings(max_s=0.4, sample_ms=20, stable_samples=2)


class World:
    """A page sample that shows an empty result (or not), as the browser reports it."""

    def __init__(self, *, awaiting: bool) -> None:
        self.awaiting = awaiting
        self.samples = 0

    async def evaluate(self, script: str, mode: str = "main") -> dict[str, Any]:
        self.samples += 1
        return {
            "length": 400,
            "ready": "complete",
            "challenge": False,
            "changingNumbers": False,
            "pending": False,
            "awaitingData": self.awaiting,
            "height": 500,
            "viewport": 800,
            "pendingSections": False,
            "pendingCode": False,
        }


async def quiesce(world: World, data_pending: Any) -> tuple[bool, float]:
    started = time.monotonic()
    ended_awaiting = await _quiesce(
        world,  # type: ignore[arg-type]
        SETTINGS,
        started + SETTINGS.max_s,
        data_pending=data_pending,
    )
    return ended_awaiting, time.monotonic() - started


async def test_an_empty_result_whose_data_request_stays_open_ends_awaiting_data() -> None:
    awaiting, seconds = await quiesce(World(awaiting=True), lambda: True)
    assert awaiting
    assert seconds >= SETTINGS.max_s - 0.05  # held to the cap, not given up early


async def test_an_empty_result_whose_request_has_answered_ends_settled() -> None:
    answered = time.monotonic() + 0.1
    awaiting, seconds = await quiesce(World(awaiting=True), lambda: time.monotonic() < answered)
    assert not awaiting
    assert seconds < SETTINGS.max_s


async def test_a_page_that_is_empty_with_no_request_in_flight_is_not_held() -> None:
    # A static empty page: nothing to wait for, nothing to report.
    awaiting, seconds = await quiesce(World(awaiting=True), lambda: False)
    assert not awaiting
    assert seconds < 0.2


async def test_an_open_request_behind_a_page_that_shows_results_is_not_awaited() -> None:
    # Long-lived traffic (analytics) beside content that is already there holds nothing.
    awaiting, seconds = await quiesce(World(awaiting=False), lambda: True)
    assert not awaiting
    assert seconds < 0.2
