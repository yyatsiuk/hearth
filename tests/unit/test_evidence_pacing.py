"""Reproduce site evidence misses with ordinary pacing and with other callers."""

import asyncio
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

from hearth.config import SearchSettings
from hearth.daemon.evidence_answer import run
from hearth.daemon.schemas import EvidenceRequest
from hearth.evidence import render
from hearth.models import BlockInfo, SearchOptions, SearchResponse, SearchResult
from hearth.read_timing import HOST_QUEUE
from hearth.search import SearxngClient
from tests.support.fake_engine import page
from tests.support.paced_read import PacedReader
from tests.unit.test_evidence_answer import ListBackend, site

HOST = "docs.example.com"


async def ask(engine: PacedReader, results: int, *, wait_s: float = 6) -> tuple[int, str, float]:
    names = [f"page-{i}" for i in range(results)]
    backend = ListBackend({"one": (0.0, names)})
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
    response = reply.search.model_copy(
        update={
            "results": tuple(
                r.model_copy(update={"snippet": "The current fee is $37."})
                for r in reply.search.results
            )
        }
    )
    rendered = render(response, docs, body.query, 4000)
    return sum(doc.ok for doc in docs), rendered, reply.elapsed_ms / 1e3


@pytest.mark.parametrize("results", (5, 8))
async def test_site_evidence_reads_the_requested_pages_with_default_pacing(results: int) -> None:
    engine = PacedReader(2.35)
    read, reply, elapsed = await ask(engine, results)
    print(f"site {results}, idle: {read} read in {elapsed:.3f} s · {reply.splitlines()[-2]}")
    assert read == 5 and len(engine.starts) == 5 and engine.peak == 2
    assert all(
        b - a >= 0.49 for (_, a), (_, b) in zip(engine.starts, engine.starts[1:], strict=False)
    )


async def test_evidence_names_its_own_queue_and_attributes_snippet_figures() -> None:
    engine = PacedReader(0.03)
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
    engine.gate.record_cooldown(site("paused"), "30")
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
