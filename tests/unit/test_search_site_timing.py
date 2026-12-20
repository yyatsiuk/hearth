"""A site search's second forms are charged for engine time, not for time spent queueing.

Ten `site:` queries share two query slots and a start every 2 s. Each ends empty on its first
form and has a retry that names the host as a plain word. Measured from the call's start, every
retry waited behind the other nine first forms and found its budget used up before it began.
The loop's clock jumps to the next timer, so these runs take no real time.
"""

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest

import hearth.search.client as search_module
from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResponse
from hearth.search.backend import SearxngBackend
from hearth.search.client import SearxngClient
from hearth.search.forms import EngineTime
from hearth.search.health import FORM_PARTIAL_PREFIX
from hearth.search.output import render_search
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture

pytestmark = pytest.mark.usefixtures("jumping_clock")

HOST = "example.org"
Handler = Callable[[httpx.Request], Any]


def loop_time() -> float:
    return asyncio.get_running_loop().time()


def config(*names: str) -> httpx.Response:
    engines = [{"name": n, "categories": ["general"]} for n in names]
    return httpx.Response(200, json={"engines": engines})


class Searxng:
    """One engine, `a`: empty for `site:`, the host's page for the host as a plain word."""

    def __init__(self, *, engines: tuple[str, ...] = ("a",)) -> None:
        self.engines = engines
        self.began = clock()
        self.forms: list[tuple[float, str, str]] = []
        self.abandoned: list[tuple[str, str]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return config(*self.engines)
        q, engine = request.url.params["q"], request.url.params["engines"]
        self.forms.append((elapsed(self.began), engine, q))
        rows = await self.answer(engine, q)
        listed = [{**r, "engines": [engine]} for r in rows]
        return httpx.Response(200, json={"results": listed, "unresponsive_engines": []})

    async def answer(self, engine: str, q: str) -> list[dict[str, str]]:
        if "site:" in q:
            return []
        return [{"url": f"https://{HOST}/item", "title": "Cobalt departures", "content": ""}]

    def asked(self, *, site: bool) -> list[str]:
        return [q for _, _, q in self.forms if ("site:" in q) is site]


def client_for(fake: Searxng, **settings: Any) -> SearxngClient:
    return SearxngClient(
        SearchSettings(**settings), transport=httpx.MockTransport(fake), clock=loop_time
    )


async def test_every_query_of_a_full_batch_gets_its_host_retry() -> None:
    fake = Searxng()
    client = client_for(fake)
    queries = tuple(f"site:{HOST} cobalt {n}" for n in range(10))
    try:
        replies = await client.batch_search(queries, SearchOptions(fallback=False))
    finally:
        await client.close()

    # Twenty starts at one per 2 s, two at once at the beginning: the last is at 36 s.
    assert len(fake.asked(site=True)) == 10 and len(fake.asked(site=False)) == 10
    assert [len(reply.results) for reply in replies] == [1] * 10
    assert max(at for at, _, _ in fake.forms) <= 36.0
    assert all("second search" in reply.warnings[0] for reply in replies)


async def test_a_retry_that_cannot_begin_before_the_time_limit_is_reported_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "FORMS_LIMIT_S", 5.0)
    fake = Searxng()
    client = client_for(fake)
    queries = tuple(f"site:{HOST} cobalt {n}" for n in range(10))
    try:
        replies = await client.batch_search(queries, SearchOptions(fallback=False))
    finally:
        await client.close()

    # Ten first forms use the slots until 16 s: no retry can begin by the 5 s limit.
    assert fake.asked(site=False) == []
    for reply in replies:
        assert reply.results == () and reply.error is None
        health = reply.engines[0].reason or ""
        assert FORM_PARTIAL_PREFIX in health and "not started" in health, health
        note = next(w for w in reply.warnings if "plain word" in w)
        assert "could not be run" in note and "not started" in note, note
        assert "listed no matching page" not in " ".join(reply.warnings)


async def test_a_form_is_charged_from_the_moment_it_has_a_slot() -> None:
    # Two other searches hold both slots for 20 s. This form waits that long, then gets its 15 s.
    release = asyncio.Event()
    started: list[float] = []

    async def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return config("a")
        started.append(clock())
        if request.url.params["q"].startswith("hold"):
            await release.wait()
        else:
            await asyncio.sleep(10)
        return httpx.Response(200, json={"results": [], "unresponsive_engines": []})

    backend_under_test = SearxngBackend(
        SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend), clock=loop_time
    )
    options = SearchOptions(engines="a")
    began = clock()
    holders = [
        asyncio.create_task(backend_under_test.ask(f"hold {n}", options, ("a",), ()))
        for n in range(2)
    ]
    await asyncio.sleep(0)
    budget = EngineTime(15.0)
    try:
        form = asyncio.create_task(
            backend_under_test.ask(
                "wanted", options, ("a",), (), deadline=loop_time() + 60, engine_time=budget
            )
        )
        await asyncio.sleep(20)
        release.set()
        outcomes = await form
    finally:
        release.set()
        await asyncio.gather(*holders)
        await backend_under_test.close()

    assert elapsed(began) == 30.0 and started[-1] == began + 20.0
    assert outcomes[0].payload is not None and outcomes[0].stopped_after_s is None
    assert budget.used_s == 10.0 and budget.left_s == 5.0


async def test_a_form_that_has_a_slot_is_ended_when_its_own_engine_time_is_used() -> None:
    async def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return config("a")
        await asyncio.sleep(30)
        return httpx.Response(200, json={"results": []})

    backend_under_test = SearxngBackend(
        SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend), clock=loop_time
    )
    budget = EngineTime(15.0)
    budget.used_s = 12.0
    began = clock()
    try:
        outcomes = await backend_under_test.ask(
            "wanted",
            SearchOptions(engines="a"),
            ("a",),
            (),
            deadline=loop_time() + 60,
            engine_time=budget,
        )
    finally:
        await backend_under_test.close()

    assert elapsed(began) == 3.0
    assert outcomes[0].payload is None and outcomes[0].stopped_after_s == 3.0
    assert budget.left_s == 0.0


async def test_a_second_form_is_not_started_when_the_first_used_the_engine_time() -> None:
    # The first form takes 16 s of engine time at the 15 s limit; nothing is left for the retry.
    class Slow(Searxng):
        async def answer(self, engine: str, q: str) -> list[dict[str, str]]:
            if "site:" in q:
                await asyncio.sleep(16)
            return await super().answer(engine, q)

    fake = Slow()
    client = client_for(fake)
    try:
        reply = await client.search(f"site:{HOST} cobalt", SearchOptions(fallback=False))
    finally:
        await client.close()

    assert fake.asked(site=False) == [] and reply.results == ()
    assert any("could not be run" in w for w in reply.warnings), reply.warnings
    assert "one search form incomplete: not started" in render_search(reply)


def settled(reply: SearchResponse) -> str:
    return render_search(reply)


class FourEngines(Searxng):
    """The packaged four: naver is the one engine that lists the host as a plain word, slowly."""

    def __init__(self, naver_s: float) -> None:
        super().__init__(engines=("duckduckgo web", "yandex", "yahoo", "naver"))
        self.naver_s = naver_s

    async def answer(self, engine: str, q: str) -> list[dict[str, str]]:
        on_site = engine == "naver" and "site:" not in q
        if on_site:
            try:
                await asyncio.sleep(self.naver_s)
            except asyncio.CancelledError:
                self.abandoned.append((engine, q))
                raise
        host = HOST if on_site else "elsewhere.org"
        return [{"url": f"https://{host}/item", "title": "Cobalt departures", "content": ""}]


async def test_the_host_retry_waits_for_the_slow_engine_that_lists_the_host() -> None:
    # Three engines answer with off-site pages at once, the fourth has the one page at 2.9 s.
    fake = FourEngines(naver_s=2.9)
    client = client_for(fake)
    try:
        await client.enabled_engines()
        reply = await client.search(f"site:{HOST} cobalt", SearchOptions(fallback=False))
    finally:
        await client.close()

    assert [r.url for r in reply.results] == [f"https://{HOST}/item"]
    assert fake.abandoned == []
    assert "stopped waiting" not in settled(reply)


async def test_the_host_retry_has_no_majority_cutoff_with_the_engines_named() -> None:
    fake = FourEngines(naver_s=2.9)
    client = client_for(fake)
    try:
        reply = await client.search(
            f"site:{HOST} cobalt", SearchOptions(engines="yandex,yahoo,naver", fallback=False)
        )
    finally:
        await client.close()

    assert [r.url for r in reply.results] == [f"https://{HOST}/item"]
    assert fake.abandoned == []


async def test_a_stalled_engine_still_ends_the_host_retry_at_the_engine_time_limit() -> None:
    fake = FourEngines(naver_s=3600)
    client = client_for(fake, timeout_s=15.0)
    began = clock()
    try:
        reply = await client.search(
            f"site:{HOST} cobalt", SearchOptions(engines="yandex,yahoo,naver", fallback=False)
        )
    finally:
        await client.close()

    assert reply.results == ()
    assert [name for name, _ in fake.abandoned] == ["naver"]
    assert elapsed(began) <= 15.0
    assert "naver: one search form incomplete: stopped waiting" in settled(reply)
    assert "1 of 3 engines could not be asked (no answer after 15 s)" in " ".join(reply.warnings)


class OnSite(Searxng):
    """Every form of the search lists the host's page, so the second form only adds a request."""

    async def answer(self, engine: str, q: str) -> list[dict[str, str]]:
        return [{"url": f"https://{HOST}/item", "title": "Cobalt departures", "content": ""}]


async def test_a_second_form_that_cannot_begin_leaves_the_first_listing_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "FORMS_LIMIT_S", 5.0)
    fake = OnSite()
    client = client_for(fake)
    queries = tuple(f"cobalt {n}" for n in range(10))
    try:
        replies = await client.batch_search(queries, SearchOptions(site=HOST, fallback=False))
    finally:
        await client.close()

    # Ten first forms use the slots until 16 s: none of the ten plain-query forms begins.
    assert len(fake.forms) == 10
    for reply in replies:
        assert [r.url for r in reply.results] == [f"https://{HOST}/item"]
        health = reply.engines[0].reason or ""
        assert health.startswith(FORM_PARTIAL_PREFIX + "not started"), health
