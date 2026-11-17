"""A deep search reads its first results and orders them by what the pages say."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx

from hearth.config import SearchSettings
from hearth.models import BlockInfo, DocStats, Document, ScrapeOptions, SearchOptions
from hearth.output import render_search
from hearth.search import SearxngClient
from hearth.search.deep import page_text, read_pages
from hearth.search.trees import ModelPayload, TreeModel

ENGINES = ("yahoo", "yandex")
A, B, C, D = (f"https://example.com/{name}" for name in "abcd")


def document(url: str, status: str = "ok", *, words: int = 300, kind: str | None = None,
             error: str | None = None, text: str = "Body text.") -> Document:  # fmt: skip
    block = BlockInfo(kind=kind, evidence="e", suggestion="s") if kind else None
    return Document(
        url=url,
        final_url=url,
        status=status,  # type: ignore[arg-type]
        title="Title",
        markdown=text if status == "ok" else "",
        stats=DocStats(words=words if status == "ok" else 0),
        block=block,
        error=error,
        fetched_at=datetime.now(UTC),
    )


class ReadingEngine:
    """A scrape engine that answers from a table and records what it was asked."""

    def __init__(self, pages: dict[str, Document], slow: frozenset[str] = frozenset()) -> None:
        self.pages, self.slow = pages, slow
        self.asked: list[tuple[str, ScrapeOptions | None]] = []
        self.cancelled: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.asked.append((url, options))
        if url in self.slow:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled.append(url)
                raise
        if url not in self.pages:
            raise RuntimeError("engine bug")
        return self.pages[url]

    async def close(self) -> None:
        return None


def test_a_read_says_readable_unreadable_or_nothing() -> None:
    readable = page_text(document(A, words=300, text="x" * 70_000))
    assert readable is not None and readable.readable and readable.words == 300
    assert len(readable.text) == 60_000 and readable.title == "Title"

    for dead in (
        document(A, words=12),  # a shell
        document(A, "blocked", kind="cloudflare_challenge"),
        document(A, "not_found", kind="http_404"),
        document(A, "login_wall"),
        document(A, "error", kind="network", error="DNS resolution failed"),
    ):
        text = page_text(dead)
        assert text is not None and not text.readable

    # These say something about the moment, not about the page.
    for passing in (
        document(A, "blocked", kind="rate_limited"),
        document(A, "blocked", kind="http_429"),
        document(A, "error", kind="timeout", error="timeout"),
        document(A, "error", error="Adapter timeout"),
        document(A, "error", error="Adapter endpoint returned HTTP 400"),
    ):
        assert page_text(passing) is None


async def test_reads_share_one_deadline_and_never_use_the_paid_fallback() -> None:
    engine = ReadingEngine({A: document(A), C: document(C)}, slow=frozenset({B}))

    documents = await read_pages(engine, [A, B, C, D], timeout_s=0.05)

    # B was still running at the deadline and D raised: neither is evidence.
    assert set(documents) == {A, C}
    assert engine.cancelled == [B]
    assert [url for url, _ in engine.asked] == [A, B, C, D]
    for _, options in engine.asked:
        assert options is not None and options.fallback is False and options.timeout_s == 0.05


def stump(threshold: float, left: float, right: float) -> dict[str, Any]:
    return {"feature": [0], "threshold": [threshold], "left": [-1], "right": [-2],
            "missing_left": [True], "leaf": [left, right]}  # fmt: skip


# Unreadable pages far down (-2), readable pages up (1), unread pages in between (-0.5).
PAGE_MODEL = TreeModel(
    ModelPayload.model_validate(
        {"version": 1, "trained": "2026-11-17", "engines": list(ENGINES), "features": ["pl:ok"],
         "trees": [stump(0.5, -2.0, 1.0), stump(-1.0, 1.5, 0.0)]}
    )
)  # fmt: skip


def backend(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/config":
        listed = [{"name": name, "enabled": True, "categories": ["general"]} for name in ENGINES]
        return httpx.Response(200, json={"engines": listed})
    engine = request.url.params["engines"]
    urls = {"yahoo": [A, B, C, D], "yandex": [A, B]}[engine]
    results = [{"url": u, "title": u, "engines": [engine], "positions": [rank]}
               for rank, u in enumerate(urls, start=1)]  # fmt: skip
    return httpx.Response(200, json={"results": results, "unresponsive_engines": []})


def client(engine: ReadingEngine | None, **settings: Any) -> SearxngClient:
    return SearxngClient(
        SearchSettings(min_interval_s=0, **settings),
        engine=engine,
        transport=httpx.MockTransport(backend),
        model=lambda: PAGE_MODEL,
    )


async def test_a_deep_search_reads_its_first_results_and_reorders_by_the_pages() -> None:
    engine = ReadingEngine(
        {
            A: document(A, "blocked", kind="cloudflare_challenge"),
            B: document(B, "blocked", kind="rate_limited"),
            C: document(C, words=1840),
        }
    )
    searcher = client(engine, deep_results=3, deep_timeout_s=5)
    try:
        response = await searcher.search("query", SearchOptions(deep=True))
    finally:
        await searcher.close()

    # Only the first three were read. C is readable, D was not read, B hit a rate limit
    # (which says nothing, so it counts as not read), and A is a dead end.
    assert [url for url, _ in engine.asked] == [A, B, C]
    assert [r.url for r in response.results] == [C, B, D, A]
    notes = {r.url: r.page for r in response.results}
    assert notes[B] is None and notes[D] is None
    assert notes[C] is not None and (notes[C].status, notes[C].words) == ("ok", 1840)
    assert notes[A] is not None and notes[A].reason == "cloudflare_challenge"
    assert not response.warnings
    rendered = render_search(response)
    assert "Page: read, 1,840 words" in rendered
    assert "Page: unreadable, blocked (cloudflare_challenge)" in rendered


async def test_a_plain_search_reads_nothing_and_deep_needs_an_engine() -> None:
    engine = ReadingEngine({})
    plain, bare = client(engine), client(None)
    try:
        instant = await plain.search("query")
        unread = await bare.search("query", SearchOptions(deep=True))
    finally:
        await plain.close()
        await bare.close()

    assert engine.asked == []
    assert [r.url for r in instant.results] == [A, B, C, D]
    assert all(r.page is None for r in instant.results)
    assert [r.url for r in unread.results] == [A, B, C, D]
    assert unread.warnings == ("deep requires a configured scrape engine.",)


async def test_two_deep_searches_read_at_a_time() -> None:
    reading, most = 0, 0

    class CountingEngine(ReadingEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            nonlocal reading, most
            reading += 1
            most = max(most, reading)
            await asyncio.sleep(0.02)
            reading -= 1
            return document(url)

    searcher = client(CountingEngine({}), deep_results=2)
    try:
        # Different queries, so no search is answered from another's result.
        await asyncio.gather(
            *(searcher.search(f"query {n}", SearchOptions(deep=True)) for n in range(5))
        )
    finally:
        await searcher.close()

    assert most == 4  # two searches, two pages each


async def test_max_results_cuts_after_ordering_so_a_good_page_can_move_in() -> None:
    engine = ReadingEngine(
        {A: document(A, "not_found", kind="http_404"), B: document(B), C: document(C)}
    )
    searcher = client(engine, deep_results=3)
    try:
        response = await searcher.search("query", SearchOptions(deep=True, max_results=2))
    finally:
        await searcher.close()

    assert [r.url for r in response.results] == [B, C]
