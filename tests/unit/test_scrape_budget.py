"""Recovery may extend defaults, but never a caller's explicit time limit."""

import asyncio

import pytest

from hearth.models import ScrapeOptions
from hearth.reading.request_budget import RequestBudget, current_budget


def test_omitted_timeout_survives_serialization_as_distinct_from_explicit() -> None:
    implicit = ScrapeOptions.model_validate_json(ScrapeOptions().model_dump_json())
    explicit = ScrapeOptions.model_validate_json(ScrapeOptions(timeout_s=30).model_dump_json())
    assert implicit.timeout_s is None and implicit.budget_s == 30
    assert explicit.timeout_s == 30 and explicit.budget_s == 30


async def test_extension_cannot_exceed_explicit_ceiling() -> None:
    async with RequestBudget(30, exclude_queue=False, ceiling_s=30) as budget:
        original = budget.deadline
        budget.extend_to(90)
        assert budget.deadline == pytest.approx(original, abs=0.01)


async def test_default_extension_has_a_total_ceiling() -> None:
    async with RequestBudget(30, exclude_queue=False, ceiling_s=120) as budget:
        original = budget.deadline
        budget.extend_to(300)
        assert budget.deadline == pytest.approx(original + 90, abs=0.01)


async def test_excluded_queue_wait_does_not_consume_extension_ceiling() -> None:
    async with RequestBudget(30, exclude_queue=True, ceiling_s=30) as budget:
        original = budget.deadline
        with budget.queued():
            await asyncio.sleep(0.03)
            budget.extend_to(90)
        assert 0.02 < budget.deadline - original < 0.2


@pytest.mark.parametrize("extend", [False, True])
@pytest.mark.parametrize("expired", [False, True])
async def test_child_cannot_reschedule_a_finished_or_expiring_budget(
    extend: bool, expired: bool
) -> None:
    start = asyncio.Event()

    async def child() -> None:
        await start.wait()
        budget = current_budget.get()
        assert budget is not None
        if extend:
            budget.extend_to(60)
        else:
            with budget.queued():
                assert outer.deadline == original

    async with RequestBudget(120, exclude_queue=True) as outer:
        original = outer.deadline
        if expired:
            with pytest.raises(TimeoutError):
                async with RequestBudget(0, exclude_queue=True):
                    task = asyncio.create_task(child())
                    try:
                        await asyncio.Future()
                    finally:
                        start.set()
                        await task
        else:
            async with RequestBudget(30, exclude_queue=True):
                task = asyncio.create_task(child())
            start.set()
            await task


async def test_child_leaving_a_queue_after_budget_exit() -> None:
    entered, finish = asyncio.Event(), asyncio.Event()

    async def wait_in_queue() -> None:
        budget = current_budget.get()
        assert budget is not None
        with budget.queued():
            entered.set()
            await finish.wait()

    async with RequestBudget(30, exclude_queue=True):
        task = asyncio.create_task(wait_in_queue())
        await entered.wait()
    finish.set()
    await task
