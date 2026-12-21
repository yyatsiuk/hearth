"""A time window stops waiting for reads that cannot change the rows it shows."""

import asyncio
from collections.abc import Mapping
from datetime import UTC, date, datetime

import httpx

from hearth.config import SearchSettings
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResult
from hearth.search.client import SearxngClient
from hearth.search.listing_filters import top_settled
from tests.support.fake_engine import page

TODAY = date.today().isoformat()
OLD = "2020-01-01"
URLS = [f"https://h{n}.example.org/post{n}" for n in range(10)]
# Far longer than any wait below: a search that sits out the deadline fails its own timeout.
DEADLINE_S = 15
PATIENCE_S = 2.0


class GatedEngine:
    """Reads of a gated URL end only when the test opens its gate."""

    def __init__(self, texts: Mapping[str, str], gates: Mapping[str, asyncio.Event]) -> None:
        self.texts, self.gates = texts, gates
        self.started: list[str] = []
        self.finished: list[str] = []
        self.cancelled: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.started.append(url)
        if (gate := self.gates.get(url)) is not None:
            try:
                await gate.wait()
            except asyncio.CancelledError:
                self.cancelled.append(url)
                raise
        self.finished.append(url)
        return page(url, text=self.texts.get(url, f"Published: {TODAY}"))

    async def close(self) -> None:
        return None


def client_for(engine: GatedEngine, query_results: list[str] = URLS) -> SearxngClient:
    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": []})
        rows = [{"url": u, "title": f"post {i}"} for i, u in enumerate(query_results)]
        return httpx.Response(200, json={"results": rows})

    return SearxngClient(
        SearchSettings(min_interval_s=0, deep_timeout_s=DEADLINE_S),
        engine=engine,
        transport=httpx.MockTransport(reply),
    )


def options(*, max_results: int, scrape_top: int = 0) -> SearchOptions:
    return SearchOptions(
        engines="one", time_range="week", max_results=max_results, scrape_top=scrape_top
    )


async def search(engine: GatedEngine, opts: SearchOptions, query: str = "news today") -> list[str]:
    client = client_for(engine)
    try:
        reply = await asyncio.wait_for(client.search(query, opts), PATIENCE_S)
    finally:
        await client.close()
    return [r.url for r in reply.results]


async def test_it_does_not_wait_for_reads_behind_the_rows_it_shows() -> None:
    stuck = {u: asyncio.Event() for u in URLS[5:]}  # five slow pages, ranked after the top five
    engine = GatedEngine({}, stuck)
    shown = await search(engine, options(max_results=3))
    assert shown == URLS[:3]
    # They were asked, as before, and released at once when nothing they say can matter.
    assert sorted(engine.cancelled) == sorted(URLS[5:])
    assert set(engine.started) == set(URLS)


async def test_it_waits_for_a_read_that_could_still_take_a_place_in_the_top() -> None:
    gate = asyncio.Event()
    engine = GatedEngine({}, {URLS[1]: gate, URLS[6]: asyncio.Event()})
    client = client_for(engine)
    try:
        task = asyncio.create_task(client.search("news today", options(max_results=3)))
        done, _ = await asyncio.wait({task}, timeout=0.3)
        assert not done  # the second row may still be inside the window, ahead of the others
        gate.set()
        reply = await asyncio.wait_for(task, PATIENCE_S)
    finally:
        await client.close()
    assert [r.url for r in reply.results] == URLS[:3]
    assert engine.cancelled == [URLS[6]]


async def test_a_page_outside_the_window_does_not_count_toward_the_top() -> None:
    texts = {URLS[0]: f"Published: {OLD}"}
    gate = asyncio.Event()
    engine = GatedEngine(texts, {URLS[3]: gate})
    client = client_for(engine)
    try:
        task = asyncio.create_task(client.search("news today", options(max_results=3)))
        done, _ = await asyncio.wait({task}, timeout=0.3)
        # Rows 1 and 2 are inside, row 0 was dropped, and row 3 could still be the third.
        assert not done
        gate.set()
        reply = await asyncio.wait_for(task, PATIENCE_S)
    finally:
        await client.close()
    assert [r.url for r in reply.results] == URLS[1:4]


async def test_a_quoted_phrase_keeps_the_wait_because_it_reorders_after_the_date_check() -> None:
    gate = asyncio.Event()
    engine = GatedEngine({}, {URLS[7]: gate})
    client = client_for(engine)
    try:
        task = asyncio.create_task(client.search('"news today"', options(max_results=3)))
        done, _ = await asyncio.wait({task}, timeout=0.3)
        assert not done
        gate.set()
        await asyncio.wait_for(task, PATIENCE_S)
    finally:
        await client.close()
    assert engine.cancelled == [] and URLS[7] in engine.finished


async def test_a_full_read_of_the_top_keeps_every_candidate_for_a_backfill() -> None:
    gate = asyncio.Event()
    engine = GatedEngine({}, {URLS[7]: gate})
    client = client_for(engine)
    try:
        task = asyncio.create_task(
            client.search("news today", options(max_results=3, scrape_top=1))
        )
        done, _ = await asyncio.wait({task}, timeout=0.3)
        assert not done
        gate.set()
        await asyncio.wait_for(task, PATIENCE_S)
    finally:
        await client.close()
    assert engine.cancelled == [] and URLS[7] in engine.finished


async def test_fewer_confirmed_rows_than_asked_waits_for_every_read() -> None:
    gates = {u: asyncio.Event() for u in URLS[2:4]}
    engine = GatedEngine({}, gates)
    client = client_for(engine)
    try:
        task = asyncio.create_task(client.search("news today", options(max_results=5)))
        done, _ = await asyncio.wait({task}, timeout=0.3)
        assert not done
        for gate in gates.values():
            gate.set()
        reply = await asyncio.wait_for(task, PATIENCE_S)
    finally:
        await client.close()
    assert [r.url for r in reply.results] == URLS[:5]
    assert engine.cancelled == []


def row(n: int) -> SearchResult:
    return SearchResult(title=f"post {n}", url=URLS[n], snippet="")


def doc(n: int, published: str) -> Document:
    return page(URLS[n], text=f"Published: {published}")


def test_the_top_is_settled_once_enough_confirmed_rows_precede_every_read_still_out() -> None:
    rows = tuple(row(n) for n in range(5))

    def settled(finished: Mapping[str, Document | None]) -> bool:
        # A finished read never changes, so one predicate serves one search; build one per case.
        return top_settled(rows, "week", 2, asked=frozenset(URLS[:5]))(finished)

    fresh = {URLS[0]: doc(0, TODAY), URLS[1]: doc(1, TODAY)}
    assert settled(fresh)
    assert settled({**fresh, URLS[3]: None})  # a read that failed behind them changes nothing
    assert not settled({URLS[0]: doc(0, TODAY), URLS[2]: doc(2, TODAY)})  # row 1 is still out
    assert not settled({URLS[0]: doc(0, OLD), URLS[1]: doc(1, TODAY), URLS[2]: doc(2, "plain")})
    assert not settled({})


def test_a_row_that_was_never_asked_is_final_not_pending() -> None:
    rows = tuple(row(n) for n in range(4))
    settled = top_settled(rows, "week", 2, asked=frozenset({URLS[0], URLS[2], URLS[3]}))
    assert settled({URLS[0]: doc(0, TODAY), URLS[2]: doc(2, TODAY)})


def test_a_read_that_did_not_come_back_in_time_counts_as_not_confirmed() -> None:
    failed = Document(
        url=URLS[0], final_url=URLS[0], status="error", error="timed out",
        fetched_at=datetime.now(UTC),
    )  # fmt: skip
    rows = tuple(row(n) for n in range(3))
    asked = frozenset(URLS[:3])
    assert not top_settled(rows, "week", 1, asked=asked)({URLS[0]: failed})
    assert top_settled(rows, "week", 1, asked=asked)({URLS[0]: failed, URLS[1]: doc(1, TODAY)})
