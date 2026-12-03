"""A page that never stops loading is read as it stands (docs/DESIGN.md 5, Still loading)."""

import asyncio

import pytest

from hearth.engine.ladder import still_loading
from hearth.models import ScrapeOptions
from hearth.reading.request_budget import RequestBudget
from hearth.reading.timing import ReadTiming, timeout_step


async def test_a_navigation_that_finishes_in_time_is_returned() -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5

    async def navigation() -> str:
        await asyncio.sleep(0.01)
        return "response"

    assert await still_loading.in_time(navigation(), lambda: deadline, 1.0) == "response"


async def test_a_navigation_still_running_at_the_reserve_is_given_up() -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.4
    cancelled = asyncio.Event()

    async def navigation() -> str:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "never"

    with pytest.raises(still_loading.Late):
        await still_loading.in_time(navigation(), lambda: deadline, 0.3)
    assert cancelled.is_set()
    assert loop.time() < deadline - 0.2  # the reserve is left for the capture


async def test_a_failing_navigation_still_raises_its_own_error() -> None:
    async def navigation() -> str:
        raise ValueError("net::ERR_NAME_NOT_RESOLVED")

    loop = asyncio.get_running_loop()
    with pytest.raises(ValueError, match="NAME_NOT_RESOLVED"):
        await still_loading.in_time(navigation(), lambda: loop.time() + 5, 1.0)


@pytest.mark.parametrize(("budget_s", "reserve"), [(30, 2.5), (120, 2.5), (3, 0.6), (8, 1.6)])
def test_a_short_read_keeps_back_a_share_of_its_time(budget_s: float, reserve: float) -> None:
    assert still_loading.reserve_s(budget_s) == pytest.approx(reserve)


class Unanswered:
    """A reader whose main document never answered; nothing else may be asked of it."""

    failure = None
    response = None


async def test_no_response_is_said_in_words() -> None:
    async with RequestBudget(5, exclude_queue=False) as budget:
        with pytest.raises(still_loading.StillLoading) as caught:
            await still_loading.read_as_it_stands(
                None,  # type: ignore[arg-type]  # never touched without a response
                Unanswered(),  # type: ignore[arg-type]
                "https://slow.example.org/",
                ScrapeOptions(),
                lambda: budget.deadline,
            )
        assert budget.timing.seen == "no_response"
    assert isinstance(caught.value, TimeoutError)
    assert str(caught.value) == "Read timed out: the site sent no response"


def test_a_timeout_says_what_it_saw_and_what_to_try() -> None:
    timing = ReadTiming()
    timing.site.start()
    timing.site.stop()
    generic = timeout_step(timing)
    assert "use another source" in generic and "timeout_s (CLI --timeout)" in generic
    assert "Retry this URL separately" not in generic
    assert "memory" not in generic
    timing.seen = "no_response"
    assert timeout_step(timing).startswith("The site sent no response in time")
    assert "--timeout" not in timeout_step(timing)
    timing.seen = "no_text"
    loading = timeout_step(timing, remembered=True)
    assert loading.startswith("The page was still loading and showed no text")
    assert "timeout_s (CLI --timeout)" in loading
    assert "An immediate retry answers from memory for two minutes" in loading
