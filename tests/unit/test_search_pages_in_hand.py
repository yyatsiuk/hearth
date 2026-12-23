"""An `evidence` call's search ends once the pages its order names have been read."""

import asyncio
import time

import httpx

from hearth.config import SearchSettings
from hearth.models import SearchOptions
from hearth.search.backend import pages_in_hand
from hearth.search.client import SearxngClient
from hearth.search.order_so_far import OrderSoFar
from tests.unit.test_search_stragglers import TimedBackend, health

# The default engines: only their search ends by the readings (backend.py, prioritize).
CORE = {"duckduckgo web": 0.0, "yahoo": 0.0, "yandex": 0.02}


async def search(delays: dict[str, float], read_after: int) -> tuple[float, list[int], list[str]]:
    settings = SearchSettings(min_interval_s=0)
    backend = TimedBackend(delays)

    async def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            listed = [{"name": n, "enabled": True, "categories": ["general"]} for n in delays]
            return httpx.Response(200, json={"engines": listed})
        return await backend(request)

    client = SearxngClient(settings, transport=httpx.MockTransport(serve))
    seen: list[int] = []
    in_hand = asyncio.Event()

    def ordered(order: OrderSoFar) -> None:
        seen.append(order.engines)
        if order.engines >= read_after:
            in_hand.set()

    pages_in_hand.set(in_hand)
    began = time.monotonic()
    try:
        response = await client.search("query", SearchOptions(), on_order=ordered)
    finally:
        await client.close()
    return time.monotonic() - began, seen, [n for n, (ok, _) in health(response).items() if ok]


async def test_the_last_engine_is_not_waited_for_once_the_pages_are_read() -> None:
    took, seen, _ = await search({**CORE, "naver": 1.2}, read_after=3)
    assert took < 0.8
    assert seen[-1] == 3


async def test_without_the_pages_in_hand_the_search_waits_as_before() -> None:
    took, seen, answered = await search({**CORE, "naver": 0.9}, read_after=9)
    assert took >= 0.9
    # With every engine in, the search orders the results itself: no order so far is made.
    assert seen[-1] == 3
    assert "naver" in answered
