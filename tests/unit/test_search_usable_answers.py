"""Only an answer that can reach the listing counts toward giving up on a slow engine.

A search gives up a stalled engine once most engines have answered with results. Rows credited
to another engine are dropped by fusion, and rows off the host are dropped by a site search's
filter: an engine that returned only those has contributed nothing, and must not be what lets
the search cancel the one engine whose page is valid. The loop's clock jumps to the next timer.
"""

import asyncio
from typing import Any

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResponse
from hearth.search.client import SearxngClient
from hearth.search.forms import EngineOutcome, usable_rows
from hearth.search.parsing import SearchPayload, site_filter
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture

pytestmark = pytest.mark.usefixtures("jumping_clock")

PAGE = "https://example.org/item"
ELSEWHERE = "https://elsewhere.org/item"


def row(url: str, engine: str | None, *, credited: str | None = None) -> dict[str, Any]:
    named = credited or engine
    return {
        "url": url,
        "title": "Cobalt departures",
        "content": "Cobalt departures",
        **({"engines": [named]} if named else {}),
    }


class Engines:
    """Each engine answers after its own delay with the rows `rows(engine, q)` gives it."""

    def __init__(self, delays: dict[str, float], rows: Any, *, attributed: bool = True) -> None:
        self.delays, self.rows, self.attributed = delays, rows, attributed
        self.abandoned: list[str] = []
        self.asked: list[tuple[str, str]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            engines = [{"name": n, "categories": ["general"]} for n in self.delays]
            return httpx.Response(200, json={"engines": engines})
        engine, q = request.url.params["engines"], request.url.params["q"]
        self.asked.append((engine, q))
        try:
            await asyncio.sleep(self.delays[engine])
        except asyncio.CancelledError:
            self.abandoned.append(engine)
            raise
        return httpx.Response(
            200, json={"results": self.rows(engine, q, self.attributed), "unresponsive_engines": []}
        )


async def search(
    fake: Engines, query: str, options: SearchOptions | None = None
) -> tuple[SearchResponse, float]:
    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        transport=httpx.MockTransport(fake),
        clock=asyncio.get_running_loop().time,
    )
    began = clock()
    try:
        reply = await client.search(
            query, options or SearchOptions(engines=",".join(fake.delays), fallback=False)
        )
    finally:
        await client.close()
    return reply, elapsed(began)


def foreign(engine: str, q: str, attributed: bool) -> list[dict[str, Any]]:
    """`one` and `two` answer at once with rows another engine owns; `slow` has the page."""
    if engine == "slow":
        return [row(PAGE, engine)]
    return [row(ELSEWHERE, engine, credited="other")]


async def test_rows_credited_to_another_engine_do_not_cancel_the_engine_with_the_page() -> None:
    fake = Engines({"one": 0, "two": 0, "slow": 2.9}, foreign)

    reply, took = await search(fake, "cobalt")

    assert [r.url for r in reply.results] == [PAGE]
    assert fake.abandoned == [] and took == 2.9


def credited(engine: str, q: str, attributed: bool) -> list[dict[str, Any]]:
    return [row(PAGE if engine != "stalled" else ELSEWHERE, engine if attributed else None)]


@pytest.mark.parametrize("attributed", [True, False])
async def test_rows_credited_to_the_engine_or_to_none_still_let_the_search_give_up(
    attributed: bool,
) -> None:
    fake = Engines({"one": 0, "two": 0, "stalled": 3600}, credited, attributed=attributed)

    reply, took = await search(fake, "cobalt")

    assert fake.abandoned == ["stalled"] and took == 2.5
    assert [r.url for r in reply.results] == [PAGE]


def off_the_host(engine: str, q: str, attributed: bool) -> list[dict[str, Any]]:
    """`site:` is ignored by `one` and `two`; `slow` honours it, and has nothing for other forms."""
    if engine == "slow":
        return [row(PAGE, engine)] if "site:" in q else []
    return [row(ELSEWHERE, engine)]


async def test_off_site_rows_do_not_cancel_the_engine_that_has_the_page_on_the_host() -> None:
    fake = Engines({"one": 0, "two": 0, "slow": 2.9}, off_the_host)

    reply, _ = await search(fake, "site:example.org cobalt")

    assert [r.url for r in reply.results] == [PAGE]
    assert fake.abandoned == []
    assert {q for _, q in fake.asked} == {"site:example.org cobalt"}  # no second search needed


def on_the_host(engine: str, q: str, attributed: bool) -> list[dict[str, Any]]:
    return [row(PAGE, engine)]


async def test_on_site_rows_from_most_engines_still_let_a_site_search_give_up() -> None:
    fake = Engines({"one": 0, "two": 0, "stalled": 3600}, on_the_host)

    reply, took = await search(fake, "site:example.org cobalt")

    assert fake.abandoned == ["stalled"] and took == 2.5
    assert [r.url for r in reply.results] == [PAGE]


PACKAGED = {"duckduckgo web": 0.0, "yandex": 0.0, "yahoo": 0.0, "naver": 2.0}


def three_fast_foreign(engine: str, q: str, attributed: bool) -> list[dict[str, Any]]:
    if engine == "naver":
        return [row(PAGE, engine)]
    return [row(ELSEWHERE, engine, credited="other")]


async def test_the_shortened_wait_of_the_default_engines_needs_rows_that_can_be_used() -> None:
    # Without the rule three fast answers would end the wait at 1.35 s, before naver's at 2.0 s.
    fake = Engines(PACKAGED, three_fast_foreign)

    reply, took = await search(fake, "cobalt", SearchOptions(fallback=False))

    assert [r.url for r in reply.results] == [PAGE]
    assert fake.abandoned == [] and took == 2.0


def three_fast_usable(engine: str, q: str, attributed: bool) -> list[dict[str, Any]]:
    return [row(PAGE if engine != "naver" else ELSEWHERE, engine)]


async def test_the_shortened_wait_still_applies_to_fast_engines_that_answer_for_themselves() -> (
    None
):
    fake = Engines({**PACKAGED, "naver": 3600}, three_fast_usable)

    _, took = await search(fake, "cobalt", SearchOptions(fallback=False))

    assert fake.abandoned == ["naver"] and took < 2.5


def test_a_row_is_usable_when_it_is_credited_to_the_engine_or_to_none_and_is_on_the_host() -> None:
    site = site_filter("site:example.org cobalt")

    def answer(*rows: dict[str, Any]) -> EngineOutcome:
        return EngineOutcome("one", SearchPayload.model_validate({"results": rows}))

    assert usable_rows(answer(row(ELSEWHERE, "one")))
    assert usable_rows(answer(row(ELSEWHERE, None)))
    assert not usable_rows(answer(row(ELSEWHERE, "one", credited="other")))
    assert not usable_rows(answer())
    assert not usable_rows(EngineOutcome("one", reason="HTTP 503"))
    assert not usable_rows(answer(row(ELSEWHERE, "one")), site)
    assert usable_rows(answer(row(ELSEWHERE, "one"), row(PAGE, "one")), site)
    assert not usable_rows(answer(row(PAGE, "one", credited="other")), site)
