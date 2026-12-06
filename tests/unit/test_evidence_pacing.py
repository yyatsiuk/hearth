"""Reproduce site evidence misses with ordinary pacing and with other callers."""

import asyncio
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.early_reads import EarlyReadSet
from hearth.config import PolicySettings, SearchSettings
from hearth.daemon.evidence_answer import run
from hearth.models import (
    BlockInfo,
    Document,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
    SearchResult,
)
from hearth.reading.timing import HOST_QUEUE
from hearth.search.client import SearxngClient
from hearth.tools.requests import EvidenceRequest
from tests.support.fake_engine import FakeEngine, page
from tests.support.paced_read import PacedReader
from tests.unit.test_evidence_answer import ListBackend, site

HOST = "docs.example.com"
# These two callers occupy both slots before the request starts. Their spacing adds no coverage.
BUSY_HOST = PolicySettings(allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0)


async def ask(engine: PacedReader, results: int, *, wait_s: float = 6) -> tuple[int, str, float]:
    names = [f"page-{i}" for i in range(results)]
    backend = ListBackend({"one": (0.0, names)}, snippet="The current fee is $37.")
    search = SearxngClient(
        SearchSettings(min_interval_s=0),
        transport=httpx.MockTransport(backend),
    )
    body = EvidenceRequest(
        cwd=str(Path.cwd()),
        query="What is the current fee?",
        options=SearchOptions(site=HOST, engines="one"),
        wait_s=wait_s,
    )

    async def receive() -> dict[str, str]:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    try:
        reply = await run(engine, engine.gate, body, Request({"type": "http"}, receive), search)
    finally:
        await search.close()
    docs = tuple(p.document for p in reply.pages if p.document is not None)
    rendered = render(reply.search, docs, body.query, 4000)
    return sum(doc.ok for doc in docs), rendered, reply.elapsed_ms / 1e3


@pytest.mark.slow
@pytest.mark.parametrize("results", (5, 8))
async def test_site_evidence_reads_the_requested_pages_with_default_pacing(results: int) -> None:
    # Real 0.5 s host spacing still overlaps two reads. The fifth cannot even start
    # by the ordinary 1.75 s cutoff and needs the site queue allowance.
    engine = PacedReader(0.8)
    read, reply, elapsed = await ask(engine, results, wait_s=2)
    print(f"site {results}, idle: {read} read in {elapsed:.3f} s · {reply.splitlines()[-2]}")
    assert read == 5 and len(engine.starts) == 5 and engine.peak == 2
    assert all(
        b - a >= 0.49 for (_, a), (_, b) in zip(engine.starts, engine.starts[1:], strict=False)
    )


@pytest.mark.slow
async def test_evidence_names_its_own_queue_and_attributes_snippet_figures() -> None:
    engine = PacedReader(0.03, policy=BUSY_HOST)
    async with engine.gate.slot(site("competing-1")), engine.gate.slot(site("competing-2")):
        read, reply, elapsed = await ask(engine, 8, wait_s=1)
    print(f"site 8, busy: {read} read in {elapsed:.3f} s · {reply.splitlines()[-2]}")
    assert read == 0 and not engine.starts
    assert "hearth did not ask yet" in reply and "host admission" in reply
    assert "Search snippets only" in reply and "Snippet: The current fee is $37." in reply
    assert "scrape" in reply and "timeout" not in reply
    assert all(site(f"page-{i}") in reply for i in range(5))
    assert (await engine.scrape(site("page-0"))).ok


async def test_evidence_reports_retry_after_separately_from_its_queue() -> None:
    engine = PacedReader(0.03)
    # A 429 pauses the whole host; other statuses pause only the address that answered.
    engine.gate.record_cooldown(site("paused"), "30", http_status=429)
    read, reply, elapsed = await ask(engine, 5, wait_s=1)
    assert read == 0 and not engine.starts and elapsed < 1
    assert "rate limited until" in reply and "host admission" not in reply


def test_evidence_names_unrequested_addresses_omitted_by_the_reply_budget() -> None:
    query = "What is the current fee?"
    results = tuple(
        SearchResult(
            url=site(f"{i}/" + "path-" * 40),
            title="Fee schedule " * 12,
            snippet="The current fee is $37.",
        )
        for i in range(5)
    )
    docs = tuple(
        page(result.url, text="").model_copy(
            update={
                "status": "error",
                "block": BlockInfo(kind=HOST_QUEUE, evidence="", suggestion=""),
            }
        )
        for result in results
    )
    reply = render(SearchResponse(query=query, results=results), docs, query, 1000)
    omitted = sum(result.url not in reply for result in results)
    assert len(reply) <= 1000 and 0 < omitted < len(results)
    assert f"{omitted} unrequested URLs omitted" in reply


@pytest.mark.slow
async def test_saturated_site_without_a_read_returns_at_the_original_deadline() -> None:
    engine = PacedReader(0.03, policy=BUSY_HOST)
    # `wait_s` is the caller's deadline. 1 s is the shortest the request accepts; the
    # default of 6 s only stretches the same wait.
    async with engine.gate.slot(site("competing-1")), engine.gate.slot(site("competing-2")):
        read, reply, elapsed = await ask(engine, 8, wait_s=1)
    print(f"site 8, saturated: {read} read in {elapsed:.3f} s · {reply.splitlines()[-2]}")
    assert read == 0 and not engine.starts
    assert "hearth did not ask yet" in reply and "host admission" in reply
    assert 0.7 < elapsed < 2.6


@pytest.mark.slow
@pytest.mark.parametrize(("results", "expected"), [(2, 1), (4, 3)])
async def test_site_extends_only_reads_delayed_behind_its_first_success(
    results: int, expected: int
) -> None:
    # At the 1.25 s deadline, the first read has finished. The second was admitted
    # before it finished and is still reading. With four results, the third
    # entered after the first finished and the fourth is still queued.
    engine = PacedReader(0.90)
    read, reply, elapsed = await ask(engine, results, wait_s=1.5)
    assert read == expected and "timeout" in reply
    if results == 2:
        assert elapsed < 1.5


async def test_site_does_not_accept_a_read_completed_after_an_unextended_cutoff() -> None:
    now = asyncio.get_running_loop().time()

    class LateReader(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            nonlocal now
            # Model tasks finishing together after the deadline callback was delayed.
            now += 0.2
            return page(url)

    reads = EarlyReadSet(
        LateReader(), pages=2, until=now + 1, prefer_s=0.05, most=0, queue_allowance_s=0.5
    )
    reads.clock = lambda: now
    reads.order([site("first"), site("second")], deadline=now + 0.1)
    pages = await reads.read()
    assert all(p.document and not p.document.ok for p in pages)


@pytest.mark.slow
async def test_site_discards_a_late_read_past_the_extension_cap() -> None:
    loop = asyncio.get_running_loop()
    delay = 0.0

    class StalledReader(PacedReader):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            nonlocal delay
            doc = await super().scrape(url, options)
            if len(self.starts) == 2:
                # The deadline loop cannot run while an event-loop stall is in progress.
                delay = 0.75
            return doc

    reader = StalledReader(0.03)
    now = loop.time()
    reads = EarlyReadSet(
        reader, pages=2, until=now + 2, prefer_s=0.05, most=0, queue_allowance_s=0.1
    )
    reads.clock = lambda: loop.time() + delay
    reads.order([site("first"), site("second")], deadline=now + 0.9)
    pages = await reads.read()
    assert len(reader.starts) == 2
    assert reads.clock() > now + 1
    assert sum(p.document is not None and p.document.ok for p in pages) == 1
