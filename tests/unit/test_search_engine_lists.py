"""The client asks SearXNG once per engine and fuses the lists itself."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

import hearth.search.backend as backend_module
from hearth.cache.store import SQLiteCache
from hearth.config import SearchSettings
from hearth.models import SearchOptions
from hearth.search.client import SearxngClient
from hearth.search.parsing import PLAIN_WORDS_ENGINE, PLAIN_WORDS_NOTE

ENGINES = f"yahoo,{PLAIN_WORDS_ENGINE},yandex"


class EngineBackend:
    """A SearXNG fake that refuses anything but a one-engine JSON search."""

    def __init__(self, lists: dict[str, list[str]], status: dict[str, int] | None = None) -> None:
        self.lists, self.status = lists, status or {}
        self.queries: dict[str, str] = {}
        self.calls = 0
        self.forms: dict[str, list[str]] = {}
        self.started: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        assert request.url.path == "/search"
        assert params["format"] == "json" and params["pageno"] == "1"
        assert "categories" not in params, "categories would add that category's engines"
        engines = params["engines"].split(",")
        assert len(engines) == 1, f"one request named {len(engines)} engines"
        engine = engines[0]
        self.started.append(engine)
        queries = self.forms.setdefault(engine, [])
        assert params["q"] not in queries, f"{engine} was asked the same form twice"
        queries.append(params["q"])
        self.queries.setdefault(engine, params["q"])
        self.calls += 1
        if engine in self.status:
            return httpx.Response(self.status[engine])
        results: list[dict[str, Any]] = [
            {
                "url": url,
                "title": url,
                "content": params["q"],
                "engines": [engine],
                "positions": [rank],
            }
            for rank, url in enumerate(self.lists.get(engine, []), start=1)
        ]
        return httpx.Response(200, json={"results": results, "unresponsive_engines": []})

    def reset(self) -> None:
        self.queries = {}
        self.forms = {}
        self.started = []


def client_for(backend: EngineBackend, **kwargs: Any) -> SearxngClient:
    settings = SearchSettings(min_interval_s=0)
    return SearxngClient(settings, transport=httpx.MockTransport(backend), **kwargs)


async def test_client_asks_and_closes_the_supplied_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = EngineBackend({"one": ["https://example.com/guide"]})
    transport = httpx.MockTransport(engine)
    backend = backend_module.SearxngBackend(SearchSettings(), transport=transport)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_: pytest.fail("unexpected HTTP"))
    with patch.object(transport, "aclose", wraps=transport.aclose) as closed:
        client = SearxngClient(backend=backend)
        try:
            await client.search("guide", SearchOptions(engines="one"))
            assert engine.queries == {"one": "guide"}
        finally:
            await client.close()
        closed.assert_awaited_once_with()


async def test_plain_query_goes_unchanged_to_every_engine_and_is_fused() -> None:
    backend = EngineBackend(
        {
            "yahoo": ["https://example.com/a", "https://example.com/b"],
            PLAIN_WORDS_ENGINE: ["https://example.com/b"],
            "yandex": ["https://example.com/c"],
        }
    )
    client = client_for(backend)
    try:
        response = await client.search("postgres advisory locks", SearchOptions(engines=ENGINES))
    finally:
        await client.close()

    assert backend.queries == dict.fromkeys(ENGINES.split(","), "postgres advisory locks")
    assert not response.warnings
    assert [(e.name, e.ok) for e in response.engines] == [
        ("yahoo", True),
        (PLAIN_WORDS_ENGINE, True),
        ("yandex", True),
    ]
    assert [(r.url, r.engines) for r in response.results] == [
        ("https://example.com/b", (PLAIN_WORDS_ENGINE, "yahoo")),
        ("https://example.com/a", ("yahoo",)),
        ("https://example.com/c", ("yandex",)),
    ]


async def test_search_syntax_reaches_duckduckgo_as_plain_words_and_health_says_so() -> None:
    backend = EngineBackend(
        {
            PLAIN_WORDS_ENGINE: [
                "https://github.com/x/issues/memory",
                "https://other.org/off-site",
            ],
            "yahoo": ["https://github.com/x/issues/memory"],
        }
    )
    client = client_for(backend)
    query = '"RuntimeError: CUDA out of memory" fix'
    try:
        response = await client.search(query, SearchOptions(engines=ENGINES, site="github.com"))
    finally:
        await client.close()

    sent = f"site:github.com {query}"
    assert backend.queries == {
        "yahoo": sent,
        PLAIN_WORDS_ENGINE: "github.com RuntimeError CUDA out of memory fix",
        "yandex": sent,
    }
    assert backend.forms == {
        "yahoo": [sent, query],
        PLAIN_WORDS_ENGINE: [
            "github.com RuntimeError CUDA out of memory fix",
            "RuntimeError CUDA out of memory fix",
        ],
        "yandex": [sent, query],
    }
    # Plain-words rewrite stays a note on the engine's health line; the dropped off-site
    # result is reported in one warning line because fewer than max_results remained.
    assert response.warnings == ("1 result from another site was dropped for site:github.com.",)
    assert [(e.name, e.ok, e.reason) for e in response.engines] == [
        ("yahoo", True, None),
        (PLAIN_WORDS_ENGINE, True, PLAIN_WORDS_NOTE),
        ("yandex", True, "no results"),
    ]
    # The site filter still applies to what DuckDuckGo returned for the plain words.
    assert [(r.url, r.engines) for r in response.results] == [
        ("https://github.com/x/issues/memory", (PLAIN_WORDS_ENGINE, "yahoo")),
    ]


async def test_syntax_without_duckduckgo_changes_nothing() -> None:
    backend = EngineBackend({"yahoo": ["https://example.com/a"]})
    client = client_for(backend)
    try:
        response = await client.search('"exact"', SearchOptions(engines="yahoo,yandex"))
    finally:
        await client.close()
    assert backend.queries == {"yahoo": '"exact"', "yandex": '"exact"'}
    assert not response.warnings and [e.reason for e in response.engines] == [None, "no results"]


async def test_a_failed_duckduckgo_keeps_its_failure_reason_on_a_syntax_query() -> None:
    backend = EngineBackend({"yahoo": ["https://example.com/a"]}, status={PLAIN_WORDS_ENGINE: 500})
    client = client_for(backend)
    try:
        response = await client.search('"exact"', SearchOptions(engines=ENGINES))
    finally:
        await client.close()
    health = {e.name: (e.ok, e.reason) for e in response.engines}
    assert health[PLAIN_WORDS_ENGINE] == (False, "HTTPStatusError")


async def test_one_engine_failing_does_not_fail_the_search() -> None:
    backend = EngineBackend(
        {"yahoo": ["https://example.com/a"], "yandex": ["https://example.com/b"]},
        status={PLAIN_WORDS_ENGINE: 500},
    )
    client = client_for(backend)
    try:
        response = await client.search("q", SearchOptions(engines=ENGINES))
    finally:
        await client.close()

    assert [r.url for r in response.results] == ["https://example.com/a", "https://example.com/b"]
    assert [(e.name, e.ok, e.reason) for e in response.engines] == [
        ("yahoo", True, None),
        (PLAIN_WORDS_ENGINE, False, "HTTPStatusError"),
        ("yandex", True, None),
    ]
    assert not response.warnings


async def test_every_engine_failing_reports_the_backend_warning() -> None:
    backend = EngineBackend({}, status={"yahoo": 500, "yandex": 502})
    client = client_for(backend)
    try:
        response = await client.search("q", SearchOptions(engines="yahoo,yandex"))
    finally:
        await client.close()
    assert not response.results
    assert response.warnings and "invalid or failed" in response.warnings[0]
    assert [(e.name, e.ok) for e in response.engines] == [("yahoo", False), ("yandex", False)]


async def test_pacing_is_taken_once_per_search_and_engines_are_asked_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    starts: list[tuple[float, str]] = []
    all_three = asyncio.Event()
    yield_once = asyncio.sleep

    async def advance_clock(delay: float) -> None:
        nonlocal now
        # Like a real sleep, work that is already due (dispatched requests) runs first.
        await yield_once(0)
        now += delay

    monkeypatch.setattr(backend_module.asyncio, "sleep", advance_clock)

    async def backend(request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        assert "," not in engine
        starts.append((now, engine))
        if len(starts) % 3 == 0:
            all_three.set()
        # Each request waits for its siblings: a serial fan-out would never get here.
        await asyncio.wait_for(all_three.wait(), 10)
        return httpx.Response(200, json={"results": []})

    client = SearxngClient(
        SearchSettings(min_interval_s=5), transport=httpx.MockTransport(backend), clock=lambda: now
    )
    options = SearchOptions(engines="a,b,c")
    try:
        await client.search("first", options)
        all_three.clear()
        await client.search("second", options)
        all_three.clear()
        await client.search("third", options)
        now = 100.0  # A long idle period saves exactly two more starts.
        for query in ("fourth", "fifth", "sixth", "seventh"):
            all_three.clear()
            await client.search(query, options)
    finally:
        await client.close()

    expected = [0, 0, 5, 100, 100, 105, 110]
    assert [at for at, _ in starts] == [at for at in expected for _ in range(3)]
    assert sorted(engine for _, engine in starts) == sorted(["a", "b", "c"] * len(expected))


@pytest.mark.parametrize("requested", ["a,b,c", "c,a,b"])
async def test_engine_requests_start_in_the_requested_order(requested: str) -> None:
    # "c,a,b" is neither alphabetical nor reversed alphabetical, so only the request wins.
    backend = EngineBackend({})
    client = client_for(backend)
    try:
        await client.search("query", SearchOptions(engines=requested))
    finally:
        await client.close()
    assert backend.started == requested.split(",")


async def test_a_syntax_search_is_cached_with_its_health_note(tmp_path: Path) -> None:
    urls = ["https://example.com/a"]
    backend = EngineBackend({"yahoo": urls, PLAIN_WORDS_ENGINE: urls})
    cache = SQLiteCache(tmp_path / "cache.db")
    client = client_for(backend, cache=cache)
    options = SearchOptions(engines=ENGINES, max_results=1)
    try:
        first = await client.search('"exact phrase"', options)
        backend.reset()
        second = await client.search('"exact phrase"', options)
    finally:
        await client.close()
    assert not first.cached and not first.warnings
    assert second.cached and second.engines == first.engines
    assert PLAIN_WORDS_NOTE in [e.reason for e in second.engines]
    assert backend.calls == 3


async def test_an_engine_is_judged_only_by_its_own_response() -> None:
    def backend(request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        # SearXNG fell back to its defaults for "typo" and reports one of them failing.
        failed = [["yahoo", "timeout"]] if engine == "typo" else []
        if engine == "yandex":
            failed = [["yandex", "Too Many Requests"]]
        return httpx.Response(200, json={"results": [], "unresponsive_engines": failed})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        response = await client.search("q", SearchOptions(engines="yahoo,typo,yandex"))
    finally:
        await client.close()
    assert [(e.name, e.ok, e.reason) for e in response.engines] == [
        ("yahoo", True, "no results"),
        ("typo", True, "no results"),
        ("yandex", False, "rate-limited: Too Many Requests"),
    ]


async def test_a_bucket_that_never_refills_stops_after_two_starts() -> None:
    backend = EngineBackend({"yahoo": ["https://example.com/a"]})
    client = SearxngClient(
        SearchSettings(min_interval_s=float("inf")), transport=httpx.MockTransport(backend)
    )
    options = SearchOptions(engines="yahoo")
    try:
        for query in ("first", "second"):
            await client.search(query, options)
            backend.reset()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await client.search("third", options)
        assert backend.calls == 2
    finally:
        await client.close()
