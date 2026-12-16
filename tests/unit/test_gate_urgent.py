"""An evidence call's plain requests start before renders queued for the same host."""

import asyncio
from itertools import pairwise

import pytest

from hearth.config import PolicySettings, Settings
from hearth.policy.gate import PolicyGate
from hearth.request_context import host_place, urgent
from tests.unit.test_host_order import Place

URL = "https://docs.example.com/page"


def gate(limit: int) -> PolicyGate:
    defaults = PolicySettings(
        allow_private_hosts=True,
        default_max_concurrency=limit,
        default_min_interval_s=0.05,
        default_jitter_s=0,
    )
    return PolicyGate(Settings(policy_defaults=defaults))


@pytest.mark.slow
async def test_urgent_requests_start_before_requests_queued_earlier_for_the_host() -> None:
    policy, started = gate(1), []

    async def request(name: str, hold: float, first: bool = False) -> None:
        urgent.set(first)  # each task has its own context
        async with policy.slot(URL):
            started.append(name)
            await asyncio.sleep(hold)

    holding = asyncio.create_task(request("render 1", 0.2))
    await asyncio.sleep(0.01)
    queued = [asyncio.create_task(request(f"render {i}", 0.2)) for i in (2, 3)]
    await asyncio.sleep(0.01)
    plain = [asyncio.create_task(request(f"plain {i}", 0.01, first=True)) for i in (1, 2)]
    await asyncio.gather(holding, *queued, *plain)
    # The host's limit still holds: the render in progress keeps its slot.
    assert started[:3] == ["render 1", "plain 1", "plain 2"]
    assert sorted(started[3:]) == ["render 2", "render 3"]


async def test_limits_and_spacing_still_hold_for_urgent_requests() -> None:
    policy, starts = gate(2), []

    async def request() -> None:
        urgent.set(True)
        async with policy.slot(URL):
            starts.append(asyncio.get_running_loop().time())
            await asyncio.sleep(0.01)

    await asyncio.gather(*(request() for _ in range(4)))
    gaps = [later - earlier for earlier, later in pairwise(starts)]
    assert all(gap >= 0.045 for gap in gaps), gaps


async def test_an_urgent_request_that_gives_up_lets_the_others_start() -> None:
    policy, started = gate(1), []

    async def request(name: str, hold: float, first: bool = False) -> None:
        urgent.set(first)
        async with policy.slot(URL):
            started.append(name)
            await asyncio.sleep(hold)

    holding = asyncio.create_task(request("render 1", 0.1))
    await asyncio.sleep(0.01)
    queued = asyncio.create_task(request("render 2", 0.01))
    plain = asyncio.create_task(request("plain", 0.01, first=True))
    await asyncio.sleep(0.02)
    plain.cancel()
    await asyncio.gather(holding, queued, plain, return_exceptions=True)
    assert started == ["render 1", "render 2"]


async def test_a_calls_better_ranked_render_starts_before_its_lower_ranked_plain_request() -> None:
    # Result 1's plain request was refused, so its render is its only reading; result 6's
    # plain request, queued earlier, waits for it (host_order.py).
    policy, started, call = gate(1), [], object()
    all_queued = asyncio.Event()

    async def request(name: str, place: Place | None, *, first: bool = False) -> None:
        urgent.set(first)
        host_place.set(place)
        async with policy.slot(URL):
            started.append(name)
            await all_queued.wait()

    holding = asyncio.create_task(request("other work", None))
    await asyncio.sleep(0.01)
    sixth = asyncio.create_task(request("plain 6", Place(call, 5), first=True))
    await asyncio.sleep(0.01)
    first_render = asyncio.create_task(request("render 1", Place(call, 0, only_render=True)))
    await asyncio.sleep(0.01)
    all_queued.set()
    await asyncio.gather(holding, sixth, first_render)
    assert started == ["other work", "render 1", "plain 6"]
