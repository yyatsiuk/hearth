"""The two forms of a `site` search are asked side by side when that takes nothing from anyone.

The loop's clock jumps to the next timer, so these runs take no real time.
"""

import asyncio

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResponse
from hearth.search.client import SearxngClient
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture

pytestmark = pytest.mark.usefixtures("jumping_clock")

HOST = "example.org"
SCOPED = f"site:{HOST} cobalt"


class Engines:
    """Every form takes 1 s and lists one page of the host, named for the engine and the form.

    A `refusing` engine answers 429 to the `site:` form, and would list a page for the plain one.
    """

    def __init__(self) -> None:
        self.refusing: set[str] = set()
        self.holding = asyncio.Event()
        self.began = 0.0
        self.sent: list[tuple[float, str, str]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        engine, q = request.url.params["engines"], request.url.params["q"]
        self.sent.append((elapsed(self.began), engine, q))
        await asyncio.sleep(1)
        if q == "held":
            await self.holding.wait()
        form = "site" if "site:" in q else "plain"
        if engine in self.refusing and form == "site":
            return httpx.Response(429)
        name = f"{engine}-{form}"
        url = f"https://{HOST}/{name}"
        row = {"url": url, "title": f"Cobalt {name}", "content": f"cobalt notes of {name}"}
        return httpx.Response(200, json={"results": [{**row, "engines": [engine]}]})

    def asked(self, engine: str) -> list[tuple[float, str]]:
        return [(at, q) for at, name, q in self.sent if name == engine]


def client_for(fake: Engines) -> SearxngClient:
    loop = asyncio.get_running_loop()
    return SearxngClient(SearchSettings(), transport=httpx.MockTransport(fake), clock=loop.time)


async def scoped(client: SearxngClient, fake: Engines) -> SearchResponse:
    """A `site` search after the start bucket has refilled; `fake.sent` holds only its requests."""
    await asyncio.sleep(10)
    fake.sent.clear()
    fake.began = clock()
    options = SearchOptions(engines="one,two", site=HOST, fallback=False)
    return await client.search("cobalt", options)


async def warm(client: SearxngClient) -> None:
    await client.search("cobalt", SearchOptions(engines="one,two", fallback=False))


def listing(reply: SearchResponse) -> list[tuple[str, float | None]]:
    return [(r.url, r.score) for r in reply.results]


async def test_engines_that_last_answered_are_asked_both_forms_at_once() -> None:
    fake = Engines()
    client, unwarmed = client_for(fake), client_for(Engines())
    try:
        await warm(client)
        reply = await scoped(client, fake)
        took = elapsed(fake.began)
        in_turn = await unwarmed.search(
            "cobalt", SearchOptions(engines="one,two", site=HOST, fallback=False)
        )
    finally:
        await client.close()
        await unwarmed.close()

    assert took == 1.0
    assert fake.asked("one") == [(0.0, SCOPED), (0.0, "cobalt")]
    assert listing(reply) == listing(in_turn)


async def test_a_refusing_engine_is_not_listed_and_is_then_asked_one_form() -> None:
    fake = Engines()
    client = client_for(fake)
    try:
        await warm(client)
        fake.refusing.add("two")
        first = await scoped(client, fake)
        onset = fake.asked("two")
        await scoped(client, fake)
    finally:
        await client.close()

    # The first refusal was not yet known, so both forms went; the page of the second is
    # dropped, as it would not have been asked for had the forms gone in turn.
    assert onset == [(0.0, SCOPED), (0.0, "cobalt")]
    assert not any("/two-" in r.url for r in first.results)
    assert fake.asked("two") == [(0.0, SCOPED)]
    assert fake.asked("one") == [(0.0, SCOPED), (1.0, "cobalt")]


async def test_forms_go_in_turn_until_every_engine_has_answered_again() -> None:
    fake = Engines()
    client = client_for(fake)
    try:
        await warm(client)
        fake.refusing.add("two")
        await scoped(client, fake)
        fake.refusing.clear()
        recovered = await scoped(client, fake)
        in_turn = fake.asked("two")
        await scoped(client, fake)
    finally:
        await client.close()

    assert in_turn == [(0.0, SCOPED), (1.0, "cobalt")]
    assert any(r.url.endswith("/two-plain") for r in recovered.results)
    assert fake.asked("two") == [(0.0, SCOPED), (0.0, "cobalt")]


async def test_a_second_form_follows_the_first_while_another_query_is_running() -> None:
    fake = Engines()
    client = client_for(fake)
    try:
        await warm(client)
        held = asyncio.create_task(client.search("held", SearchOptions(engines="one")))
        await scoped(client, fake)
        fake.holding.set()
        await held
    finally:
        fake.holding.set()
        await client.close()

    assert fake.asked("two") == [(0.0, SCOPED), (1.0, "cobalt")]
