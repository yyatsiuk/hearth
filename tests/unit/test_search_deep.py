"""A deep search reads its first results and orders them by what the pages say."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, SearchSettings, Settings
from hearth.daemon.documents import AdmittedEngine
from hearth.models import (
    BlockInfo,
    DocStats,
    Document,
    PageRead,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
)
from hearth.output.render import render_batch_search, render_search
from hearth.policy.gate import PolicyGate
from hearth.reading.timing import timing_scope
from hearth.request_context import copies_allowed, current_job, glancing
from hearth.search import listing
from hearth.search.client import SearxngClient
from hearth.search.deep import page_evidence, page_text, read_pages
from hearth.search.snippet_parts import UNREAD
from hearth.search.trees import ModelPayload, TreeModel
from tests.support.paced_read import PacedReader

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
        self.three_asked = asyncio.Event()

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.asked.append((url, options))
        if len(self.asked) == 3:
            self.three_asked.set()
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


class DeadlineEngine(ReadingEngine):
    """Move the loop past the collector's deadline once its reads have started."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, pages: dict[str, Document], slow: frozenset[str]
    ) -> None:
        super().__init__(pages, slow)
        self.offset = 0.0
        loop = asyncio.get_running_loop()
        real_time = loop.time
        monkeypatch.setattr(loop, "time", lambda: real_time() + self.offset)

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        if url in self.slow:
            # All ready reads get their turn before asyncio processes due timers.
            self.offset += 2
        return await super().scrape(url, options)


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
        # The proxy route is down: that is this machine, not the page.
        document(A, "error", kind="egress_unavailable", error="egress_unavailable: proxy"),
    ):
        assert page_text(passing) is None


def test_many_errors_at_once_are_this_machine_and_few_reads_are_said_out_loud() -> None:
    urls = [f"https://example.com/{n}" for n in range(10)]
    dns = {u: document(u, "error", kind="dns", error="DNS resolution failed") for u in urls[:5]}
    fine = {u: document(u) for u in urls[5:]}

    # Half the reads failed with errors: no network, not five dead pages.
    texts, warnings = page_evidence({**dns, **fine}, asked=10)
    assert set(texts) == set(urls[5:]) and "5 of 10 page reads failed" in warnings[0]

    # Two errors among ten reads are two dead pages.
    texts, warnings = page_evidence({**dict(list(dns.items())[:2]), **fine}, asked=10)
    assert len(texts) == 7 and not warnings
    assert not texts[urls[0]].readable

    # Blocked pages are classified, not errors: a search of ten walled pages is ten dead ends.
    walled = {u: document(u, "blocked", kind="cloudflare_challenge") for u in urls}
    texts, warnings = page_evidence(walled, asked=10)
    assert len(texts) == 10 and not warnings

    # Most reads missed the deadline: the order has little page evidence behind it.
    texts, warnings = page_evidence(dict(list(fine.items())[:4]), asked=10)
    assert len(texts) == 4 and "read 4 of 10 pages" in warnings[0]


async def test_reads_share_one_deadline_and_never_use_the_paid_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = DeadlineEngine(monkeypatch, {A: document(A), C: document(C)}, slow=frozenset({B}))

    reads = await read_pages(engine, [A, B, C, D], timeout_s=0.05)

    # B was still running at the deadline and D raised: neither is evidence.
    assert set(reads.documents) == {A, C}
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
    results = [{"url": u, "title": u, "content": request.url.params["q"], "engines": [engine],
                "positions": [rank]} for rank, u in enumerate(urls, start=1)]  # fmt: skip
    return httpx.Response(200, json={"results": results, "unresponsive_engines": []})


def client(
    engine: ReadingEngine | None, cache: SQLiteCache | None = None, **settings: Any
) -> SearxngClient:
    return SearxngClient(
        SearchSettings(min_interval_s=0, **settings),
        engine=engine,
        cache=cache,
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


async def test_a_deep_search_that_read_too_little_warns_and_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = DeadlineEngine(monkeypatch, {C: document(C)}, slow=frozenset({A, B}))
    cache = SQLiteCache(tmp_path / "cache.db")
    searcher = client(engine, deep_results=3, deep_timeout_s=0.05, cache=cache)
    try:
        first = await searcher.search("query", SearchOptions(deep=True))
        plain = await searcher.search("query", SearchOptions(max_results=4))
        again = await searcher.search("query", SearchOptions(deep=True))
        plain_again = await searcher.search("query", SearchOptions(max_results=4))
    finally:
        await searcher.close()

    assert first.warnings == (
        "Deep search read 1 of 3 pages for ranking. 2 unfinished at the deadline (phase unknown). "
        "The order relies mostly on the search engines.",
    )
    # The thin deep answer was not stored, so the same search reads again; the plain
    # search has its own entry and is served from it.
    assert not again.cached and len(engine.asked) == 6
    assert not plain.cached and plain_again.cached
    assert all(r.page is None for r in plain_again.results)


async def test_cancelling_the_search_cancels_its_reads() -> None:
    engine = ReadingEngine({}, slow=frozenset({A, B, C}))
    searcher = client(engine, deep_results=3, deep_timeout_s=5)
    try:
        task = asyncio.create_task(searcher.search("query", SearchOptions(deep=True)))
        await engine.three_asked.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await searcher.close()

    assert sorted(engine.cancelled) == [A, B, C]


async def test_the_ranker_sees_the_site_restriction_as_the_engines_did(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    real = listing.rank

    def recording(query: str, *args: Any, **kwargs: Any) -> Any:
        seen.append(query)
        return real(query, *args, **kwargs)

    monkeypatch.setattr(listing, "rank", recording)
    searcher = client(ReadingEngine({}))
    try:
        await searcher.search("query", SearchOptions(site="example.com"))
    finally:
        await searcher.close()

    # Training queries carry an inline site:, so the option must look the same to the model.
    assert seen == ["site:example.com query"]


async def test_formula_ties_follow_the_models_engine_order_not_the_backends() -> None:
    def tied(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            listed = [{"name": n, "enabled": True, "categories": ["general"]}
                      for n in reversed(ENGINES)]  # fmt: skip
            return httpx.Response(200, json={"engines": listed})
        engine = request.url.params["engines"]
        url = {"yahoo": A, "yandex": B}[engine]
        result = {
            "url": url,
            "title": url,
            "content": request.url.params["q"],
            "engines": [engine],
            "positions": [1],
        }
        return httpx.Response(200, json={"results": [result], "unresponsive_engines": []})

    searcher = SearxngClient(
        SearchSettings(min_interval_s=0),
        transport=httpx.MockTransport(tied),
        model=lambda: PAGE_MODEL,
    )
    try:
        response = await searcher.search("query")
    finally:
        await searcher.close()

    # Both pages are first in one engine. The model was trained with yahoo's list first.
    assert [r.url for r in response.results] == [A, B]


def test_a_nearly_empty_page_is_not_reported_as_read() -> None:
    result = SearchResult(
        title="t", url=A, page=PageRead(status="ok", reason="nearly_empty", words=12)
    )

    assert "Page: nearly empty, 12 words" in render_search(
        SearchResponse(query="q", results=(result,))
    )


@pytest.mark.parametrize(
    "options",
    [SearchOptions(deep=True), SearchOptions(time_range="week")],
    ids=["deep", "date check"],
)
async def test_two_searches_read_pages_at_a_time(options: SearchOptions) -> None:
    """Deep reads and the date checks of a time window share one limit per client."""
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
        await asyncio.gather(*(searcher.search(f"query {n}", options) for n in range(5)))
    finally:
        await searcher.close()

    assert most == 4  # two searches, two pages each


async def test_a_page_that_reads_as_a_shell_is_marked_and_moves_down() -> None:
    engine = ReadingEngine({A: document(A, words=12), B: document(B), C: document(C)})
    searcher = client(engine, deep_results=3)
    try:
        response = await searcher.search("query", SearchOptions(deep=True))
    finally:
        await searcher.close()

    assert [r.url for r in response.results] == [B, C, D, A]
    shell = response.results[-1].page
    assert shell is not None and (shell.status, shell.reason, shell.words) == (
        "ok",
        "nearly_empty",
        12,
    )
    assert "Page: nearly empty, 12 words" in render_search(response)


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


async def test_pages_read_to_order_a_search_are_marked_as_such() -> None:
    # The engine skips its archive and open-copy routes for these reads: a copy would send
    # every blocked result of every deep search to the archive and outlast the deadline.
    seen: list[tuple[str, bool, bool]] = []

    class Inner:
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            seen.append((current_job.get(), copies_allowed.get(), glancing.get()))
            return Document(url=url, final_url=url, status="ok", fetched_at=datetime.now(UTC))

    # Through the daemon's own admission, routing included: a first version marked these
    # reads with a new job kind, which the routing settings have no route for, and every
    # deep read failed while a fake engine passed the test.
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    engine = AdmittedEngine(Inner(), PolicyGate(settings))
    read = await read_pages(engine, ["http://127.0.0.1/a", "http://127.0.0.1/b"], 5.0)
    assert sorted(read.documents) == ["http://127.0.0.1/a", "http://127.0.0.1/b"]
    # Live only, and a glance: what the page shows once it is still, no scroll pass.
    assert seen == [("scrape", False, True), ("scrape", False, True)]
    assert copies_allowed.get() is True and glancing.get() is False  # the marks end with the reads


async def test_deep_listing_keeps_engine_quote_and_adds_evidence_and_its_publication_date() -> None:
    engine = ReadingEngine(
        {
            A: document(A, text="The lunar relay carries 37 tonnes of shielding.").model_copy(
                update={"meta": {"published_time": "2023-04-05"}}
            ),
            B: document(B, "blocked", kind="http_403"),
        }
    )

    def listings(request: httpx.Request) -> httpx.Response:
        assert request.url.params["q"] == "lunar relay shielding"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": A, "title": "Lunar relay", "content": "The engine's original quote."},
                    {"url": B},
                ]
            },
        )

    client = SearxngClient(engine=engine, transport=httpx.MockTransport(listings))
    try:
        response = await client.search(
            "lunar relay shielding", SearchOptions(engines="one", deep=True)
        )
    finally:
        await client.close()
    listing = next(r for r in response.results if r.url == A)
    assert listing.snippet.startswith("The engine's original quote.\nPage passage: ")
    assert "37 tonnes" in listing.snippet and listing.published == "2023-04-05"
    blocked = next(r for r in response.results if r.url == B)
    assert "Page passage:" not in blocked.snippet and blocked.published is None


async def test_deep_search_uses_effective_dates_missing_from_the_listings() -> None:
    opening = "Crosstown bus timetable and stop information. " * 8
    engine = ReadingEngine(
        {
            A: document(A, text="Effective January 2, 2023 through February 2, 2023\n" + opening),
            B: document(B, text="Effective January 2, 2026\n" + opening),
        }
    )

    def listings(request: httpx.Request) -> httpx.Response:
        assert request.url.params["q"] == "2026 crosstown bus timetable"
        return httpx.Response(
            200,
            json={"results": [{"url": url, "title": "Crosstown bus timetable"} for url in (A, B)]},
        )

    client = SearxngClient(engine=engine, transport=httpx.MockTransport(listings))
    options = SearchOptions(engines="one", deep=True)
    try:
        response = await client.search("2026 crosstown bus timetable", options)
    finally:
        await client.close()

    assert [r.url for r in response.results] == [B, A]
    assert "Page dates: Effective: 2026-01-02" in response.results[0].snippet
    assert "Period ended before 2026" in response.results[1].snippet


async def test_the_reply_prints_the_whole_passage_and_the_dates_beside_a_bounded_quote() -> None:
    # The quote must not use up the space reserved for the passage and dates.
    facts = " ".join(
        f"Relay {n} carries {30 + n} tonnes of lunar shielding past the far-side station."
        for n in range(40)
    )
    engine = ReadingEngine({A: document(A, text="Effective January 2, 2026\n" + facts)})
    quote = "The lunar relay programme in brief. " * 25  # 900 characters

    def listings(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"url": A, "content": quote}]})

    client = SearxngClient(engine=engine, transport=httpx.MockTransport(listings))
    try:
        deep = await client.search(
            "lunar relay shielding tonnes", SearchOptions(engines="one", deep=True)
        )
        plain = await client.search("lunar relay shielding tonnes", SearchOptions(engines="one"))
    finally:
        await client.close()

    for reply in (render_search(deep), render_batch_search((deep, deep))):
        lines = reply.splitlines()
        passage = next(line for line in lines if line.startswith("   Page passage: "))
        assert 650 < len(passage) <= len("   Page passage: ") + 1200
        assert not passage.endswith("(truncated)") and "carries 30 tonnes" in passage
        assert "   Page dates: Effective: 2026-01-02" in lines
        # The engine's quote keeps its own bound, on its own line.
        assert lines[lines.index(passage) - 1].endswith("… (truncated)")
    # A search without deep prints its listing exactly as before.
    listing = plain.results[0]
    expected = f"1. {listing.title}\n   {A}\n   {quote.strip()[:587].rstrip()}… (truncated)"
    assert expected in render_search(plain) and "Page passage" not in render_search(plain)


async def test_deep_search_reports_which_deadline_losses_were_in_its_host_queue() -> None:
    # A responsive fixture returns promptly. The next nine are still between
    # admissions at the ordinary spacing when the short diagnostic run ends.
    engine = PacedReader(0.01)
    urls = [f"https://example.com/{n}" for n in range(10)]

    def listings(request: httpx.Request) -> httpx.Response:
        engine_name = request.url.params["engines"]
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": url, "title": f"Fixture {n}", "engines": [engine_name]}
                    for n, url in enumerate(urls)
                ],
                "unresponsive_engines": [],
            },
        )

    searcher = SearxngClient(
        SearchSettings(min_interval_s=0, deep_timeout_s=0.05),
        engine=engine,
        transport=httpx.MockTransport(listings),
    )
    try:
        response = await searcher.search("fixture", SearchOptions(deep=True, engines="test"))
    finally:
        await searcher.close()
    assert len(engine.starts) == 1
    warning = " ".join(response.warnings)
    assert (
        "1 of 10" in warning and "9 held at hearth's host admission (including pacing)" in warning
    )
    assert "scrape" in warning
    assert "Deep read: not requested while waiting for hearth's host admission" in render_search(
        response
    )


async def test_deadline_after_admission_is_not_a_host_queue_gap_without_site_timing() -> None:
    engine = PacedReader(1, measure_site=False)
    reads = await read_pages(engine, [A], timeout_s=0.05)
    assert len(engine.starts) == 1
    _, warnings = page_evidence(reads.documents, 1, gaps=reads.gaps)
    assert "unfinished at the deadline (phase unknown)" in warnings[0]
    assert "host admission" not in warnings[0]


async def test_window_distinguishes_the_navigation_budget_from_a_transport_failure() -> None:
    class TimedReader(ReadingEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            timing = timing_scope.get()
            assert timing is not None
            if url == A:
                # The browser reserved the last part of the page budget to capture the page.
                timing.seen = "no_response"
            if url == B:
                with pytest.raises(TimeoutError), timing.reader.measure():
                    raise TimeoutError
            return document(url, "error", kind="timeout", error="Timed out")

    reads = await read_pages(TimedReader({}), [A, B, C], 10, verify_dates=True)
    assert reads.date_gaps == {A: UNREAD, B: UNREAD}
    assert reads.documents[C].status == "error"  # Independent upstream timeout.
