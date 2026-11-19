"""An evidence call's plain requests start before renders queued for the same host."""

import asyncio
from itertools import pairwise

from hearth.config import PolicySettings, Settings
from hearth.policy import PolicyGate
from hearth.request_context import urgent

URL = "https://docs.example.com/page"


def gate(limit: int) -> PolicyGate:
    defaults = PolicySettings(
        allow_private_hosts=True,
        default_max_concurrency=limit,
        default_min_interval_s=0.05,
        default_jitter_s=0,
    )
    return PolicyGate(Settings(policy_defaults=defaults))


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
