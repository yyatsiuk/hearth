"""`/v1/evidence`: the search and the reads in one call, reads begun while engines answer."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

import hearth.daemon.app as app_module
from hearth.answers.evidence import client as evidence_client
from hearth.config import (
    EvidenceEarlySettings,
    EvidenceEnoughSettings,
    PolicySettings,
    SearchSettings,
    Settings,
)
from hearth.models import Document, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from hearth.search.client import SearxngClient
from hearth.search.fusion import EngineList
from hearth.tools.requests import (
    EvidenceAnswer,
    EvidencePage,
    EvidenceRead,
    EvidenceReadRequest,
    EvidenceRequest,
    SearchRequest,
)
from hearth.tools.service_errors import ServiceError
from tests.support.fake_engine import page
from tests.support.platform import ABSOLUTE_CWD, SLOW_MACHINE
from tests.unit.test_evidence_read_daemon import serve_daemon

ENGINES = "one,two,slow"


def site(name: str) -> str:
    return f"https://docs.example.com/{name}"


class ListBackend:
    """A SearXNG fake: each engine answers its own list after its own delay."""

    def __init__(self, lists: dict[str, tuple[float, list[str]]], *, snippet: str = "") -> None:
        self.lists = lists
        self.snippet = snippet

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        assert request.url.path == "/search" and "," not in engine
        delay, names = self.lists[engine]
        await asyncio.sleep(delay)
        results: list[dict[str, Any]] = [
            {
                "url": site(name),
                "title": name,
                "content": self.snippet,
                "engines": [engine],
                "positions": [rank],
            }
            for rank, name in enumerate(names, start=1)
        ]
        return httpx.Response(200, json={"results": results, "unresponsive_engines": []})


# One and two agree on a (first and first) and c (third and second) before slow answers.
LISTS = {
    "one": (0.0, ["a", "b", "c"]),
    "two": (0.05, ["a", "c", "d"]),
    "slow": (0.6, ["e", "a"]),
}


@pytest.mark.slow
async def test_the_search_shows_each_engines_list_as_it_answers() -> None:
    seen: list[tuple[str, ...]] = []

    def answered(lists: tuple[EngineList, ...]) -> None:
        seen.append(tuple(item.engine for item in lists))

    search = SearxngClient(
        SearchSettings(min_interval_s=0), transport=httpx.MockTransport(ListBackend(LISTS))
    )
    try:
        await search.search("query", SearchOptions(engines=ENGINES), on_answer=answered)
    finally:
        await search.close()
    assert seen == [("one",), ("one", "two"), ("one", "two", "slow")]


class GatedBackend(ListBackend):
    """A ListBackend whose engines answer when the test opens their gate, not after a delay."""

    def __init__(self, lists: dict[str, tuple[float, list[str]]]) -> None:
        super().__init__(lists)
        self.gates = {engine: asyncio.Event() for engine in lists}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        await self.gates[request.url.params["engines"]].wait()
        return await super().__call__(request)


async def test_requested_order_survives_engines_answering_in_reverse() -> None:
    # Three engines, each first with a different page: all three pages score 1 at rank 1, so
    # fusion's tie-break "first requested engine" (search/fusion.py, _sort_key) alone orders
    # them. The URLs run against requested order alphabetically, and against the order of
    # answers, so neither a name sort nor completion order can pass.
    names = {"one": "zulu", "two": "alpha", "three": "mike"}
    backend = GatedBackend({engine: (0.0, [name]) for engine, name in names.items()})
    seen: list[tuple[str, ...]] = []
    # Each answer opens the next gate when on_answer sees it: answers arrive three, two, one.
    opens = iter(["two", "one"])

    def answered(lists: tuple[EngineList, ...]) -> None:
        seen.append(tuple(item.engine for item in lists))
        if engine := next(opens, None):
            backend.gates[engine].set()

    search = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    backend.gates["three"].set()
    try:
        response = await search.search(
            "query", SearchOptions(engines="one,two,three"), on_answer=answered
        )
    finally:
        await search.close()
    assert [r.url for r in response.results] == [site("zulu"), site("alpha"), site("mike")]
    assert [e.name for e in response.engines] == ["one", "two", "three"]
    # Each call lists the engines that have answered, walked in requested order, so the
    # second and third calls put the earlier-requested engine first although it answered later.
    assert seen == [("three",), ("two", "three"), ("one", "two", "three")]


class TimedEngine:
    """Pages read at once, except those named slow; when each read began."""

    def __init__(self, slow: tuple[str, ...] = ()) -> None:
        self.slow = slow
        self.started: dict[str, float] = {}

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.started[url] = asyncio.get_running_loop().time()
        if url in self.slow:
            await asyncio.sleep(0.2)
        return page(url, text="Read " + url)

    async def close(self) -> None:
        return None


@asynccontextmanager
async def daemon(
    monkeypatch: pytest.MonkeyPatch,
    engine: TimedEngine,
    early: EvidenceEarlySettings,
    backend: ListBackend,
    **tuning: Any,
) -> AsyncIterator[Callable[[], httpx.AsyncClient]]:
    monkeypatch.setattr(app_module, "create_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(app_module, "configure_logging", lambda *args: logging.getLogger("test"))
    monkeypatch.setattr(
        app_module,
        "SearxngClient",
        lambda settings, **kwargs: SearxngClient(
            SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend), **kwargs
        ),
    )
    settings = Settings(
        policy_defaults=PolicySettings(allow_private_hosts=True), evidence_early=early, **tuning
    )
    async with serve_daemon(settings) as connect:
        yield connect


async def ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    early: EvidenceEarlySettings,
    *,
    pages: int = 3,
    slow: tuple[str, ...] = (site("c"),),
    within: str | None = None,
    delayed_search: bool = False,
) -> tuple[EvidenceAnswer, dict[str, float], float]:
    engine = TimedEngine(slow=slow)
    body = EvidenceRequest(
        cwd=str(tmp_path),
        query="question",
        options=SearchOptions(engines=ENGINES, site=within),
        pages=pages,
        wait_s=3,
    )
    # Only the two search-overlap tests measure when the engines answered.
    lists = LISTS if delayed_search else {key: (0.0, names) for key, (_, names) in LISTS.items()}
    backend = ListBackend(lists, snippet="A reader's question and its answer.")
    async with daemon(monkeypatch, engine, early, backend) as connect, connect() as http:
        sent = asyncio.get_running_loop().time()
        response = await http.post("/v1/evidence", json=body.model_dump(mode="json"))
        assert response.status_code == 200, response.text
    reply = EvidenceAnswer.model_validate(response.json())
    return reply, {url: at - sent for url, at in engine.started.items()}, sent


@pytest.mark.slow
async def test_pages_the_first_engines_agree_on_are_read_while_the_search_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply, started, _ = await ask(
        monkeypatch, tmp_path, EvidenceEarlySettings(), delayed_search=True
    )
    # a and c begin once one and two have answered, long before slow answers at 0.6 s.
    early = max(started[site("a")], started[site("c")])
    assert early < 0.4 * SLOW_MACHINE and early < started[site("e")] - 0.1, started
    assert started[site("e")] >= 0.55 and site("b") not in started, started
    assert reply.search_ms >= 550
    # The reply's pages are the search's distinct results in the final order (a, listed by
    # three engines; c by two; then e, first in one), the first three read.
    assert [p.url for p in reply.pages] == [r.url for r in reply.search.results]
    read = [p.url for p in reply.pages if p.document is not None and p.document.ok]
    assert read == [site("a"), site("c"), site("e")]


@pytest.mark.slow
async def test_with_early_reads_off_nothing_is_read_before_the_search_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply, started, _ = await ask(
        monkeypatch, tmp_path, EvidenceEarlySettings(enabled=False), delayed_search=True
    )
    assert min(started.values()) >= 0.55, started
    assert sum(p.document is not None and p.document.ok for p in reply.pages) == 3


@pytest.mark.parametrize(("within", "read"), [(None, 3), ("docs.example.com", 5)])
async def test_a_search_restricted_to_one_site_waits_for_every_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, within: str | None, read: int
) -> None:
    # The final order is a, c, e, b, d; b and d come 0.2 s after the others.
    slow = (site("b"), site("d"))
    reply, _, _ = await ask(
        monkeypatch, tmp_path, EvidenceEarlySettings(), pages=5, slow=slow, within=within
    )
    assert sum(p.document is not None and p.document.ok for p in reply.pages) == read


@pytest.mark.slow
@pytest.mark.parametrize(("extend", "waited"), [(True, False), (False, True)])
async def test_only_a_wait_left_unset_limits_the_wait_for_the_first_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extend: bool, waited: bool
) -> None:
    async def slow_first(
        self: TimedEngine, url: str, options: ScrapeOptions | None = None
    ) -> Document:
        if url == site("a"):
            await asyncio.sleep(1.5)
        return page(url, text="Read " + url)

    monkeypatch.setattr(TimedEngine, "scrape", slow_first)
    body = EvidenceRequest(
        cwd=str(tmp_path),
        query="question",
        options=SearchOptions(engines=ENGINES),
        wait_s=3,
        extend=extend,
    )
    lists = {key: (0.0, names) for key, (_, names) in LISTS.items()}
    settings = {"evidence_enough": EvidenceEnoughSettings(first_kept_s=0.3)}
    async with (
        daemon(
            monkeypatch, TimedEngine(), EvidenceEarlySettings(), ListBackend(lists), **settings
        ) as connect,
        connect() as http,
    ):
        response = await http.post("/v1/evidence", json=body.model_dump(mode="json"))
    first = EvidenceAnswer.model_validate(response.json()).pages[0]
    assert first.url == site("a") and first.document is not None
    assert first.document.ok is waited, first.document.error


class _Client:
    """A daemon client answering `/v1/evidence` with a reply given, or 404 (older daemon)."""

    def __init__(self, reply: EvidenceAnswer | None, response: SearchResponse) -> None:
        self.reply, self.response = reply, response
        self.calls: list[str] = []

    async def evidence(self, request: EvidenceRequest) -> EvidenceAnswer:
        self.calls.append("evidence")
        if self.reply is None:
            raise ServiceError("Daemon request failed (404)", 404)
        return self.reply

    async def search(self, request: SearchRequest) -> SearchResponse:
        self.calls.append("search")
        return self.response

    async def evidence_read(
        self, request: EvidenceReadRequest, *, enough: bool = False
    ) -> EvidenceRead:
        self.calls.append(f"evidence_read enough={enough}")
        pages = tuple(
            EvidencePage(url=url, document=page(url, text="Old " + url) if i < 2 else None)
            for i, url in enumerate(request.urls)
        )
        return EvidenceRead(pages=pages, elapsed_ms=0)


RESPONSE = SearchResponse(
    query="question",
    results=tuple(SearchResult(title=name, url=site(name)) for name in ("a", "a/", "b", "c")),
)
REQUEST = SearchRequest(cwd=ABSOLUTE_CWD, query="question")


async def test_the_client_pairs_each_reading_with_its_result() -> None:
    # The daemon read the first distinct results: a (and its copy a/ is left out), b, c.
    distinct = [site("a"), site("b"), site("c")]
    pages = (
        EvidencePage(url=distinct[0], document=page(distinct[0], text="Page a")),
        EvidencePage(url=distinct[1], document=page(distinct[1], text="Page b")),
        EvidencePage(url=distinct[2], document=None),
    )
    reply = EvidenceAnswer(search=RESPONSE, pages=pages, search_ms=1, elapsed_ms=2)
    shown, documents = await evidence_client.search_and_read(
        _Client(reply, RESPONSE),  # type: ignore[arg-type]
        REQUEST,
        pages=2,
        wait_s=3,
    )
    assert [r.url for r in shown.results] == distinct
    assert [d.markdown.split()[-1] for d in documents] == ["a", "b"]


async def test_reads_that_do_not_match_the_results_are_shown_unread() -> None:
    pages = (EvidencePage(url=site("x"), document=page(site("x"), text="Page x")),)
    reply = EvidenceAnswer(search=RESPONSE, pages=pages, search_ms=1, elapsed_ms=2)
    _, documents = await evidence_client.search_and_read(
        _Client(reply, RESPONSE),  # type: ignore[arg-type]
        REQUEST,
        pages=2,
        wait_s=3,
    )
    assert [d.status for d in documents] == ["error", "error"]


async def test_a_daemon_without_the_endpoint_reads_every_page_of_a_site_search() -> None:
    daemon = _Client(None, RESPONSE)
    within = SearchRequest(
        cwd=ABSOLUTE_CWD, query="question", options=SearchOptions(site="example.com")
    )
    await evidence_client.search_and_read(daemon, within, pages=2, wait_s=3)  # type: ignore[arg-type]
    assert daemon.calls == ["evidence", "search", "evidence_read enough=False"]


async def test_a_daemon_without_the_endpoint_gets_the_search_and_then_the_reads() -> None:
    daemon = _Client(None, RESPONSE)
    shown, documents = await evidence_client.search_and_read(
        daemon,  # type: ignore[arg-type]
        REQUEST,
        pages=2,
        wait_s=3,
    )
    assert daemon.calls == ["evidence", "search", "evidence_read enough=True"]
    assert [d.markdown for d in documents] == [f"Old {site('a')}", f"Old {site('b')}"]
    assert len(shown.results) == 3


@pytest.mark.slow
async def test_general_search_replies_with_its_first_page_and_the_requested_reading_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def delayed(
        self: TimedEngine, url: str, options: ScrapeOptions | None = None
    ) -> Document:
        self.started[url] = asyncio.get_running_loop().time()
        if url in (site("c"), site("d")):
            await asyncio.sleep(1.2)
        if url == site("b"):
            await asyncio.sleep(0.8)
        return page(url, text="Read " + url)

    monkeypatch.setattr(TimedEngine, "scrape", delayed)
    reply, _, _ = await ask(monkeypatch, tmp_path, EvidenceEarlySettings(enabled=False), pages=5)
    assert [p.url for p in reply.pages if p.document and p.document.ok] == [
        site("a"),
        site("e"),
        site("b"),
    ]
