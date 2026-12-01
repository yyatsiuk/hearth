"""A search does not wait for an engine that has stalled once most engines have answered."""

import asyncio
import time
from typing import Any

import httpx

from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResponse
from hearth.search import SearxngClient

STALLED = 30.0  # far beyond any test's patience: a wait for it fails the test's time check


class TimedBackend:
    """A SearXNG fake: each engine answers after its own delay, with its own results."""

    def __init__(self, delays: dict[str, float], empty: frozenset[str] = frozenset()) -> None:
        self.delays, self.empty = delays, empty
        self.abandoned: list[str] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        assert "," not in engine and request.url.path == "/search"
        try:
            await asyncio.sleep(self.delays[engine])
        except asyncio.CancelledError:
            self.abandoned.append(engine)
            raise
        results: list[dict[str, Any]] = (
            []
            if engine in self.empty
            else [
                {
                    "url": f"https://example.com/{engine}",
                    "title": engine,
                    "content": request.url.params["q"],
                    "engines": [engine],
                }
            ]
        )
        return httpx.Response(200, json={"results": results, "unresponsive_engines": []})


async def ask(backend: TimedBackend, wait_s: float) -> tuple[SearchResponse, float]:
    settings = SearchSettings(min_interval_s=0, straggler_wait_s=wait_s)
    client = SearxngClient(settings, transport=httpx.MockTransport(backend))
    began = time.monotonic()
    try:
        response = await client.search("query", SearchOptions(engines=",".join(backend.delays)))
    finally:
        await client.close()
    return response, time.monotonic() - began


def health(response: SearchResponse) -> dict[str, tuple[bool, str | None]]:
    return {engine.name: (engine.ok, engine.reason) for engine in response.engines}


async def test_a_stalled_engine_is_given_up_once_most_engines_have_answered() -> None:
    backend = TimedBackend({"one": 0, "two": 0.02, "three": 0, "stalled": STALLED})

    response, took = await ask(backend, wait_s=0.1)

    assert took < 2
    assert health(response) == {
        "one": (True, None),
        "two": (True, None),
        "three": (True, None),
        "stalled": (False, "no answer within 0.1 s"),
    }
    assert {result.url for result in response.results} == {
        "https://example.com/one",
        "https://example.com/two",
        "https://example.com/three",
    }
    assert backend.abandoned == ["stalled"]  # its request was ended, not left running


async def test_every_engine_answering_ends_the_search_before_the_wait_is_over() -> None:
    backend = TimedBackend({"one": 0, "two": 0.02, "three": 0.05})

    response, took = await ask(backend, wait_s=10)

    assert took < 2
    assert all(ok for ok, _ in health(response).values())


async def test_without_most_engines_the_search_keeps_waiting_for_the_slow_ones() -> None:
    # One of three has answered at the wait: not most. The next answer is waited for.
    backend = TimedBackend({"one": 0, "slow": 0.4, "stalled": STALLED})

    response, took = await ask(backend, wait_s=0.05)

    assert 0.4 <= took < 2
    assert health(response)["slow"] == (True, None)
    assert health(response)["stalled"] == (False, "no answer within 0.05 s")


async def test_an_engine_that_answered_with_nothing_does_not_count_as_an_answer() -> None:
    # Two of three are back at the wait, but one of them found nothing.
    backend = TimedBackend({"one": 0, "nothing": 0, "slow": 0.4}, empty=frozenset({"nothing"}))

    response, took = await ask(backend, wait_s=0.05)

    assert took >= 0.4
    assert "https://example.com/slow" in {result.url for result in response.results}


async def test_two_engines_are_both_waited_for() -> None:
    backend = TimedBackend({"one": 0, "slow": 0.4})

    response, took = await ask(backend, wait_s=0.05)

    assert took >= 0.4
    assert all(ok for ok, _ in health(response).values())


# The packaged engine list. The early cutoff applies only to exactly this mix (search/__init__.py).
PACKAGED = ("duckduckgo web", "yandex", "yahoo", "swisscows", "naver")


class PackagedBackend(TimedBackend):
    """The same fake, also answering SearXNG's /config with the packaged general engines."""

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            engines = [{"name": name, "categories": ["general"]} for name in self.delays]
            return httpx.Response(200, json={"engines": engines})
        return await super().__call__(request)


async def ask_default(
    backend: PackagedBackend, wait_s: float, options: SearchOptions | None = None
) -> tuple[SearchResponse, float]:
    settings = SearchSettings(min_interval_s=0, straggler_wait_s=wait_s)
    client = SearxngClient(settings, transport=httpx.MockTransport(backend))
    try:
        await client.enabled_engines()  # the inventory is fetched once, outside the timing
        began = time.monotonic()
        response = await client.search("query", options or SearchOptions())
    finally:
        await client.close()
    return response, time.monotonic() - began


def packaged(**delays: float) -> PackagedBackend:
    return PackagedBackend({name: delays.get(name.split()[0], 0.0) for name in PACKAGED})


async def test_four_packaged_engines_with_both_core_engines_end_the_wait_after_a_short_grace() -> (
    None
):
    backend = packaged(naver=STALLED)

    response, took = await ask_default(backend, wait_s=5)

    assert took < 1.0  # 0.2 s grace, not the 5 s wait
    assert health(response)["naver"][0] is False
    assert backend.abandoned == ["naver"]


async def test_the_three_core_engines_wait_at_least_the_majority_floor() -> None:
    backend = packaged(swisscows=STALLED, naver=STALLED)

    response, took = await ask_default(backend, wait_s=5)

    assert 1.3 <= took < 2.5  # 1.35 s floor for three engines, still far below the 5 s wait
    assert {name for name, (ok, _) in health(response).items() if ok} == {
        "duckduckgo web",
        "yandex",
        "yahoo",
    }


async def test_without_a_core_engine_the_ordinary_wait_applies() -> None:
    backend = packaged(duckduckgo=STALLED)

    response, took = await ask_default(backend, wait_s=0.6)

    assert took >= 0.6
    assert health(response)["duckduckgo web"][0] is False


async def test_a_site_restricted_search_keeps_the_ordinary_wait() -> None:
    backend = packaged(naver=STALLED)

    _, took = await ask_default(backend, wait_s=0.6, options=SearchOptions(site="example.com"))

    assert took >= 0.6
