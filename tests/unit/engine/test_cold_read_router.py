"""Callers that ask for one cold page together: the first reads it, the rest take its cached copy.

The followers wait for the leader's cache write and then run the ordinary cache check, so
nothing travels between callers except what the cache would hand any later caller. Every
reader here is paused by the test; no request leaves the process.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from hearth.config import RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.browser.passes import PassStore, StoredCookie
from hearth.engine.direct.client import DirectClient
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource
from hearth.request_context import client_scope, glance, live_only, request_scope
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import SchemeGate

PAGE = "https://docs.example.org/en/latest/quickstart/"
BODY = "Install the package, start the server and send a first request. " * 30
CALLERS = 4


def _page(url: str = PAGE) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="ok",
        markdown=BODY,
        title="Quickstart",
        tier="browser",
        fetched_at=datetime.now(UTC),
    )


class MemoryCache:
    """Keeps what it is given by address, as the real cache does for an ordinary read."""

    def __init__(self, *, forget: bool = False) -> None:
        self.kept: dict[str, Document] = {}
        self.puts: list[Document] = []
        # A record that expires, or is invalidated, between its write and the next check.
        self.forget = forget

    async def get(self, url: str, options: ScrapeOptions) -> Document | None:
        found = self.kept.get(url)
        return found.model_copy(update={"cached": True, "tier": "cache"}) if found else None

    async def put(self, url: str, options: ScrapeOptions, document: Document) -> None:
        self.puts.append(document)
        if not self.forget:
            self.kept[url] = document


class Reader:
    """The browser read. Calls up to `hold` wait for `release`; later calls answer at once."""

    def __init__(
        self,
        *,
        hold: int = CALLERS,
        raw: RawResource | None = None,
        fail_first: bool = False,
    ) -> None:
        self.calls: list[str] = []
        self.release = asyncio.Event()
        self.hold = hold
        self.raw = raw
        self.fail_first = fail_first

    async def __call__(
        self, url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        self.calls.append(url)
        number = len(self.calls)
        if number <= self.hold:
            await self.release.wait()
        if self.fail_first and number == 1:
            raise RuntimeError("the reader broke")
        return ScrapeResult(_page(url), raw=self.raw)


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected request {request.url}")


async def _until(condition: Callable[[], bool], seconds: float = 3.0) -> None:
    async with asyncio.timeout(seconds):
        while not condition():  # noqa: ASYNC110 - polls a test double's call count, no event exists
            await asyncio.sleep(0.005)


@pytest.fixture
async def engine_with(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Callable[..., Awaitable[Engine]]]:
    engines: list[Engine] = []

    async def make(
        reader: Reader, cache: MemoryCache | None = None, passes: PassStore | None = None
    ) -> Engine:
        gate = SchemeGate()
        engine = Engine(
            Settings(
                recovery=RecoverySettings(open_copy=False, archive=False),
                browser_recovery={"enabled": False},
            ),
            cache=cache if cache is not None else MemoryCache(),
            gate=gate,
            passes=passes,
            unlock_available=False,
            direct=DirectClient(gate, transport=httpx.MockTransport(no_network)),
        )
        install_browser_read(monkeypatch, engine, reader)
        engines.append(engine)
        return engine

    yield make
    for engine in engines:
        await engine.close()


def _start(
    engine: Engine,
    options: ScrapeOptions | None = None,
    *,
    within: AbstractContextManager[None] | None = None,
) -> "asyncio.Task[Document]":
    async def read() -> Document:
        with within or nullcontext():
            return await engine.scrape(PAGE, options or ScrapeOptions())

    return asyncio.create_task(read())


async def test_four_callers_of_one_cold_page_cost_one_read(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader, cache = Reader(), MemoryCache()
    engine = await engine_with(reader, cache)
    tasks = [_start(engine) for _ in range(CALLERS)]
    await _until(lambda: len(reader.calls) >= 1)
    await asyncio.sleep(0.15)
    # The followers are behind the first reader; none has gone to the site.
    assert len(reader.calls) == 1
    reader.release.set()
    documents = await asyncio.gather(*tasks)
    assert [d.status for d in documents] == ["ok"] * CALLERS
    assert len(reader.calls) == 1 and len(cache.puts) == 1
    assert sorted(d.cached for d in documents) == [False] + [True] * (CALLERS - 1)
    assert len({d.markdown for d in documents}) == 1
    assert len(engine._cold) == 0


def _forbidding_storage() -> RawResource:
    headers = {"cache-control": "no-store"}
    return RawResource(PAGE, PAGE, 200, headers, BODY.encode(), datetime.now(UTC))


async def test_a_page_the_site_forbids_storing_is_read_by_each_caller_after_the_first(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader, cache = Reader(hold=1, raw=_forbidding_storage()), MemoryCache()
    engine = await engine_with(reader, cache)
    tasks = [_start(engine) for _ in range(CALLERS)]
    await _until(lambda: len(reader.calls) >= 1)
    reader.release.set()
    documents = await asyncio.gather(*tasks)
    # Nothing was stored and no session is named, so each follower read the page itself.
    assert [d.status for d in documents] == ["ok"] * CALLERS
    assert len(reader.calls) == CALLERS and cache.puts == []
    assert len(engine._cold) == 0


async def test_followers_of_a_page_the_site_forbids_storing_take_the_page_held_open(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader, cache = Reader(hold=1, raw=_forbidding_storage()), MemoryCache()
    engine = await engine_with(reader, cache)
    tasks = [_start(engine, within=client_scope(101)) for _ in range(CALLERS)]
    await _until(lambda: len(reader.calls) >= 1)
    reader.release.set()
    documents = await asyncio.gather(*tasks)
    # Nothing was stored; the leader's reading is still open for the session that asked.
    assert [d.status for d in documents] == ["ok"] * CALLERS
    assert len(reader.calls) == 1 and cache.puts == []
    assert sorted(d.cached for d in documents) == [False] + [True] * (CALLERS - 1)
    assert len(engine._cold) == 0


async def test_another_clients_follower_of_such_a_page_reads_it_itself(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader, cache = Reader(hold=1, raw=_forbidding_storage()), MemoryCache()
    engine = await engine_with(reader, cache)
    first = _start(engine, within=client_scope(101))
    await _until(lambda: len(reader.calls) >= 1)
    other = _start(engine, within=client_scope(202))
    await asyncio.sleep(0.05)
    reader.release.set()
    documents = await asyncio.gather(first, other)
    assert [d.cached for d in documents] == [False, False]
    assert len(reader.calls) == 2 and cache.puts == []


async def test_a_record_dropped_after_the_write_is_checked_not_assumed(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader, cache = Reader(hold=1), MemoryCache(forget=True)
    engine = await engine_with(reader, cache)
    tasks = [_start(engine) for _ in range(CALLERS)]
    await _until(lambda: len(reader.calls) >= 1)
    reader.release.set()
    documents = await asyncio.gather(*tasks)
    assert [d.status for d in documents] == ["ok"] * CALLERS
    assert [d.cached for d in documents] == [False] * CALLERS
    assert len(reader.calls) == CALLERS
    assert len(engine._cold) == 0


async def test_followers_read_for_themselves_when_the_first_reader_fails(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader = Reader(hold=1, fail_first=True)
    engine = await engine_with(reader)
    tasks = [_start(engine) for _ in range(CALLERS)]
    await _until(lambda: len(reader.calls) >= 1)
    reader.release.set()
    documents = await asyncio.gather(*tasks)
    assert sorted(d.status for d in documents) == ["error"] + ["ok"] * (CALLERS - 1)
    assert len(reader.calls) == CALLERS
    assert len(engine._cold) == 0


async def test_cancelling_the_first_reader_lets_the_followers_read(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader = Reader(hold=1)  # the first call waits for a release that never comes
    engine = await engine_with(reader)
    leader = _start(engine)
    await _until(lambda: len(reader.calls) >= 1)
    followers = [_start(engine) for _ in range(CALLERS - 1)]
    await asyncio.sleep(0.15)
    assert len(reader.calls) == 1
    leader.cancel()
    async with asyncio.timeout(3):
        documents = await asyncio.gather(*followers)
    assert [d.status for d in documents] == ["ok"] * (CALLERS - 1)
    assert len(reader.calls) == CALLERS
    assert leader.cancelled()
    assert len(engine._cold) == 0


async def test_a_follower_keeps_its_own_deadline(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader = Reader(hold=1)
    engine = await engine_with(reader)
    leader = _start(engine)
    await _until(lambda: len(reader.calls) >= 1)
    short = _start(engine, ScrapeOptions(timeout_s=0.4))
    async with asyncio.timeout(3):
        late = await short
    # The follower ran out of its own time and left; the leader was not touched.
    assert late.status == "error" and late.block and late.block.kind == "timeout"
    assert not leader.done()
    reader.release.set()
    assert (await leader).status == "ok"
    assert len(reader.calls) == 1
    assert len(engine._cold) == 0


async def test_a_follower_with_more_time_outwaits_a_shorter_leader(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader = Reader(hold=1)
    engine = await engine_with(reader)
    leader = _start(engine, ScrapeOptions(timeout_s=0.4))
    await _until(lambda: len(reader.calls) >= 1)
    patient = _start(engine, ScrapeOptions(timeout_s=20))
    async with asyncio.timeout(3):
        gave_up = await leader
    assert gave_up.block and gave_up.block.kind == "timeout"
    # The leader's deadline released the follower, which then read the page itself.
    async with asyncio.timeout(3):
        document = await patient
    assert document.status == "ok" and len(reader.calls) == 2
    assert len(engine._cold) == 0


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(ScrapeOptions(include_images=True), id="images"),
        pytest.param(ScrapeOptions(include_links=False), id="no links"),
        pytest.param(ScrapeOptions(mode="full"), id="another mode"),
        pytest.param(ScrapeOptions(wait_for="#table"), id="another wait"),
    ],
)
async def test_a_read_of_another_projection_is_not_held_behind_the_first(
    engine_with: Callable[..., Awaitable[Engine]], other: ScrapeOptions
) -> None:
    reader = Reader(hold=2)
    engine = await engine_with(reader)
    first = _start(engine)
    await _until(lambda: len(reader.calls) >= 1)
    second = _start(engine, other)
    await _until(lambda: len(reader.calls) >= 2)
    reader.release.set()
    assert [d.status for d in await asyncio.gather(first, second)] == ["ok", "ok"]
    assert len(engine._cold) == 0


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(ScrapeOptions(fresh=True), id="fresh"),
        pytest.param(ScrapeOptions(screenshots=True), id="screenshots"),
        pytest.param(ScrapeOptions(max_age_s=60), id="a freshness demand"),
    ],
)
async def test_identical_calls_that_demand_a_new_reading_each_read(
    engine_with: Callable[..., Awaitable[Engine]], options: ScrapeOptions
) -> None:
    reader = Reader(hold=2)
    engine = await engine_with(reader)
    tasks = [_start(engine, options), _start(engine, options)]
    await _until(lambda: len(reader.calls) >= 2)
    reader.release.set()
    assert [d.status for d in await asyncio.gather(*tasks)] == ["ok", "ok"]
    assert len(engine._cold) == 0


@pytest.mark.parametrize(
    "scope",
    [
        pytest.param(lambda: request_scope("batch"), id="batch"),
        pytest.param(lambda: request_scope("crawl"), id="crawl"),
        pytest.param(glance, id="glance"),
        pytest.param(live_only, id="live only"),
    ],
)
async def test_other_kinds_of_read_never_wait_for_an_ordinary_one(
    engine_with: Callable[..., Awaitable[Engine]],
    scope: Callable[[], AbstractContextManager[None]],
) -> None:
    reader = Reader(hold=2)
    engine = await engine_with(reader)
    first = _start(engine)
    await _until(lambda: len(reader.calls) >= 1)
    second = _start(engine, within=scope())
    await _until(lambda: len(reader.calls) >= 2)
    reader.release.set()
    assert [d.status for d in await asyncio.gather(first, second)] == ["ok", "ok"]
    assert len(engine._cold) == 0


async def test_an_ordinary_read_never_waits_for_another_kind_of_read(
    engine_with: Callable[..., Awaitable[Engine]],
) -> None:
    reader = Reader(hold=2)
    engine = await engine_with(reader)
    batch = _start(engine, within=request_scope("batch"))
    await _until(lambda: len(reader.calls) >= 1)
    ordinary = _start(engine)
    await _until(lambda: len(reader.calls) >= 2)
    reader.release.set()
    await asyncio.gather(batch, ordinary)
    assert len(engine._cold) == 0


async def test_a_read_that_carries_a_pass_is_never_shared(
    engine_with: Callable[..., Awaitable[Engine]], tmp_path: Path
) -> None:
    store = PassStore(tmp_path / "passes.json")
    cookie = StoredCookie(
        "cf_clearance",
        "token",
        ".example.org",
        expires=(datetime.now(UTC) + timedelta(minutes=30)).timestamp(),
        secure=True,
    )
    store.save("docs.example.org", ["docs.example.org"], [cookie])
    reader = Reader(hold=CALLERS)
    engine = await engine_with(reader, passes=store)
    tasks = [_start(engine) for _ in range(CALLERS)]
    await _until(lambda: len(reader.calls) >= 1)
    await asyncio.sleep(0.15)
    # Each caller went to the site with its own pass; none waited for another's reading.
    assert len(reader.calls) == CALLERS
    reader.release.set()
    assert [d.status for d in await asyncio.gather(*tasks)] == ["ok"] * CALLERS
    assert len(engine._cold) == 0


async def test_a_read_started_by_the_first_reader_does_not_wait_for_it(
    engine_with: Callable[..., Awaitable[Engine]], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A comparison or recovery read of the same page, begun inside the first read, would
    # otherwise wait for the read that is waiting for it.
    engine: Engine
    inner: list[Document] = []

    async def reader(
        url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        calls.append(url)
        if len(calls) == 1:
            inner.append(await engine.scrape(url, ScrapeOptions(timeout_s=5)))
        return ScrapeResult(_page(url))

    calls: list[str] = []
    engine = await engine_with(Reader())
    install_browser_read(monkeypatch, engine, reader)
    async with asyncio.timeout(3):
        outer = await engine.scrape(PAGE, ScrapeOptions(timeout_s=5))
    assert outer.status == "ok" and [d.status for d in inner] == ["ok"]
    assert len(calls) == 2
    assert len(engine._cold) == 0


async def test_warm_read_does_not_open_the_pass_store(
    engine_with: Callable[..., Awaitable[Engine]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader, cache = Reader(hold=0), MemoryCache()
    store = PassStore(tmp_path / "passes.json")
    engine = await engine_with(reader, cache, store)
    cache.kept[PAGE] = _page()

    def unexpected(host: str) -> None:
        raise AssertionError("a cache hit never needs browser credentials")

    monkeypatch.setattr(store, "for_host", unexpected)
    assert (await _start(engine)).cached
    assert not reader.calls
