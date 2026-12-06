"""A search does not wait for an engine that has stalled once most engines have answered."""

import asyncio
import re
import time
from typing import Any

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResponse
from hearth.search.client import SearxngClient
from hearth.search.health import degraded
from hearth.search.output import render_search
from hearth.tools.caller import replying

STALLED = 30.0  # far beyond any test's patience: a wait for it fails the test's time check


class TimedBackend:
    """A SearXNG fake: each engine answers after its own delay, with its own results."""

    def __init__(
        self,
        delays: dict[str, float],
        empty: frozenset[str] = frozenset(),
        off_topic: frozenset[str] = frozenset(),
    ) -> None:
        self.delays, self.empty = delays, empty
        self.off_topic = off_topic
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
                    "content": "" if engine in self.off_topic else request.url.params["q"],
                    "engines": [engine],
                }
            ]
        )
        return httpx.Response(200, json={"results": results, "unresponsive_engines": []})


async def ask(
    backend: TimedBackend, wait_s: float, max_results: int = 10
) -> tuple[SearchResponse, float]:
    settings = SearchSettings(min_interval_s=0, straggler_wait_s=wait_s)
    client = SearxngClient(settings, transport=httpx.MockTransport(backend))
    began = time.monotonic()
    try:
        options = SearchOptions(engines=",".join(backend.delays), max_results=max_results)
        response = await client.search("query", options)
    finally:
        await client.close()
    return response, time.monotonic() - began


def health(response: SearchResponse) -> dict[str, tuple[bool, str | None]]:
    return {engine.name: (engine.ok, engine.reason) for engine in response.engines}


async def test_a_stalled_engine_is_given_up_once_most_engines_have_answered() -> None:
    backend = TimedBackend({"one": 0, "two": 0.02, "three": 0, "stalled": STALLED})

    response, took = await ask(backend, wait_s=0.1)

    assert took < 2
    assert all(e.ok for e in response.engines)
    assert "stalled: slow" in render_search(response)
    assert {result.url for result in response.results} == {
        "https://example.com/one",
        "https://example.com/two",
        "https://example.com/three",
    }
    assert backend.abandoned == ["stalled"]  # its request was ended, not left running


async def test_two_given_up_engines_are_ended_in_requested_order() -> None:
    # Three of five answered: most. Requested order is neither alphabetical nor reversed.
    backend = TimedBackend(
        {"one": 0, "zz": STALLED, "two": 0, "aa": STALLED, "three": 0},
    )

    response, took = await ask(backend, wait_s=0.1)

    assert took < 2
    assert backend.abandoned == ["zz", "aa"]
    assert [e.name for e in response.engines] == ["one", "zz", "two", "aa", "three"]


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
    assert health(response)["stalled"][0]
    health_line = render_search(response).splitlines()[-1]
    match = re.search(r"stalled: slow[^\d]*(\d+(?:\.\d+)?) s", health_line)
    assert match and 0.39 <= float(match[1]) <= took + 0.05, health_line


async def test_two_contributors_fill_the_request_with_an_off_topic_engine_and_a_slow_one() -> None:
    backend = TimedBackend(
        {"one": 0, "two": 0, "irrelevant": 0, "stalled": STALLED},
        off_topic=frozenset({"irrelevant"}),
    )
    response, _ = await ask(backend, wait_s=0.05, max_results=2)
    assert {r.engines for r in response.results} == {("one",), ("two",)}
    assert not degraded(response)
    for surface in ("cli", "mcp"):
        with replying(surface, "search"):
            rendered = render_search(response)
        assert "WARNING:" not in rendered
        assert "stalled: slow" in rendered and "unresponsive" not in rendered
        assert "irrelevant: off-topic" in rendered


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


# The packaged engine list. The early cutoff applies only to exactly this mix (search/backend.py).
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
    assert "naver: slow" in render_search(response)
    assert backend.abandoned == ["naver"]


@pytest.mark.slow
async def test_the_three_core_engines_wait_at_least_the_majority_floor() -> None:
    backend = packaged(swisscows=STALLED, naver=STALLED)

    response, took = await ask_default(backend, wait_s=5)

    assert 1.3 <= took < 2.5  # 1.35 s floor for three engines, still far below the 5 s wait
    health_line = render_search(response).splitlines()[-1]
    assert "swisscows: slow" in health_line and "naver: slow" in health_line
    assert all(
        health(response)[name] == (True, None) for name in ("duckduckgo web", "yandex", "yahoo")
    )


@pytest.mark.slow
async def test_without_a_core_engine_the_ordinary_wait_applies() -> None:
    backend = packaged(duckduckgo=STALLED)

    response, took = await ask_default(backend, wait_s=0.6)

    assert took >= 0.6
    assert "duckduckgo web: slow" in render_search(response)


@pytest.mark.slow
async def test_a_site_restricted_search_keeps_the_ordinary_wait() -> None:
    backend = packaged(naver=STALLED)

    _, took = await ask_default(backend, wait_s=0.6, options=SearchOptions(site="example.com"))

    assert took >= 0.6
