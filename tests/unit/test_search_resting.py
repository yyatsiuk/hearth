"""An engine that keeps answering without results is left alone for a while.

The loop's clock jumps to the next timer, so these runs take no real time.
"""

import asyncio

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import EngineHealth, SearchOptions, SearchResponse
from hearth.search.client import SearxngClient
from tests.support.jumping_clock import jumping_clock  # noqa: F401 - a fixture

pytestmark = pytest.mark.usefixtures("jumping_clock")

DDG = "duckduckgo web"
NAMES = (DDG, "yandex", "yahoo", "naver")


class Engines:
    """Four engines of which each lists one page, or answers as `says` tells."""

    def __init__(self) -> None:
        self.says: dict[str, str] = {}
        self.asked: list[str] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            rows = [{"name": n, "categories": ["general"], "enabled": True} for n in NAMES]
            return httpx.Response(200, json={"engines": rows})
        engine = request.url.params["engines"]
        self.asked.append(engine)
        say = self.says.get(engine, "")
        if say == "nothing":
            return httpx.Response(200, json={"results": []})
        if say:
            return httpx.Response(
                200, json={"results": [], "unresponsive_engines": [[engine, say]]}
            )
        url = f"https://example.org/{engine.replace(' ', '-')}"
        row = {"url": url, "title": "Cobalt glaze", "content": "cobalt glaze", "engines": [engine]}
        return httpx.Response(200, json={"results": [row]})

    def count(self, engine: str) -> int:
        return self.asked.count(engine)


@pytest.fixture
async def fake() -> Engines:
    return Engines()


async def run(client: SearxngClient, times: int, **options: str) -> SearchResponse:
    reply = None
    for number in range(times):
        await asyncio.sleep(3)
        reply = await client.search(
            f"cobalt glaze {number}", SearchOptions(fallback=False, **options)
        )
    assert reply is not None
    return reply


def client_for(fake: Engines) -> SearxngClient:
    loop = asyncio.get_running_loop()
    return SearxngClient(SearchSettings(), transport=httpx.MockTransport(fake), clock=loop.time)


def health(reply: SearchResponse) -> EngineHealth:
    return next(e for e in reply.engines if e.name == DDG)


@pytest.mark.parametrize("say", ["nothing", "parsing error", "CAPTCHA"])
async def test_an_engine_that_keeps_refusing_is_left_alone_and_named(
    fake: Engines, say: str
) -> None:
    client = client_for(fake)
    fake.says[DDG] = say
    try:
        reply = await run(client, 6)
    finally:
        await client.close()

    assert fake.count(DDG) == 3
    assert fake.count("yandex") == 6
    assert not health(reply).ok
    assert "resting" in (health(reply).reason or "")
    assert reply.results


async def test_it_is_tried_again_and_an_answer_brings_it_back(fake: Engines) -> None:
    client = client_for(fake)
    fake.says[DDG] = "parsing error"
    try:
        await run(client, 4)
        await asyncio.sleep(300)
        await run(client, 3)
        after_one_try = fake.count(DDG)
        await asyncio.sleep(300)
        await run(client, 2)
        longer_rest = fake.count(DDG)
        await asyncio.sleep(300)
        fake.says.clear()
        reply = await run(client, 3)
    finally:
        await client.close()

    assert after_one_try == 4
    assert longer_rest == 4
    assert fake.count(DDG) == 7
    assert health(reply).ok


async def test_a_slow_or_paused_engine_and_a_site_search_do_not_start_a_rest(fake: Engines) -> None:
    client = client_for(fake)
    try:
        for say in ("timeout", "Suspended: too many requests"):
            fake.says[DDG] = say
            await run(client, 4)
        fake.says[DDG] = "nothing"
        await run(client, 4, time_range="week")
        fake.says.clear()
        before = fake.count(DDG)
        await run(client, 1)
    finally:
        await client.close()

    assert fake.count(DDG) == before + 1


async def test_an_engine_the_caller_names_is_asked_all_the_same(fake: Engines) -> None:
    client = client_for(fake)
    fake.says[DDG] = "parsing error"
    try:
        await run(client, 4)
        before = fake.count(DDG)
        await run(client, 1, engines=DDG)
    finally:
        await client.close()

    assert fake.count(DDG) > before


async def test_when_every_engine_fails_all_of_them_are_still_asked(fake: Engines) -> None:
    client = client_for(fake)
    fake.says.update(dict.fromkeys(NAMES, "parsing error"))
    try:
        await run(client, 5)
    finally:
        await client.close()

    assert {fake.count(name) for name in NAMES} == {5}
