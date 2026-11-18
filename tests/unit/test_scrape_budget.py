"""Recovery may extend defaults, but never a caller's explicit time limit."""

import asyncio

import pytest

from hearth.models import ScrapeOptions
from hearth.request_budget import RequestBudget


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
