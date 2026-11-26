"""`/v1/evidence`: an `evidence` call's search and page reads in one request.

docs/DESIGN.md section 10, Evidence for a question, Reading while the search runs. The
search is the one `/v1/search` runs. While its engines answer, the pages the first of them
agree on begin to be read (search/agreement.py, early_reads.py); when it ends, its first ten
distinct results (result_copies.py) are read as `/v1/evidence-read` reads them, the reads
begun early keeping their place. The read budget starts at the end of the search and adds
a bounded allowance for requested site-scoped reads delayed at a host that has already
answered. A caller that goes away ends the search and the reads at once.
"""

import asyncio
from dataclasses import dataclass

from fastapi import FastAPI, Request

from hearth.config import Settings
from hearth.daemon.evidence import (
    CHECK_AFTER_S,
    REPLY_S,
    _check,
    _disconnected,
    _log_fields,
    _page,
)
from hearth.daemon.schemas import EvidenceAnswer, EvidenceRequest
from hearth.early_reads import EarlyReadSet
from hearth.evidence_official import with_primary
from hearth.finance_records import finance_records, record_title
from hearth.models import SearchOptions, SearchResponse, SearchResult
from hearth.policy import PolicyGate
from hearth.ports import ScrapeEngine
from hearth.read_focus import table_url
from hearth.read_set import PageRead
from hearth.result_copies import collapse
from hearth.search import SearxngClient
from hearth.search.agreement import agreed
from hearth.search.fusion import EngineList

# The results offered to the reads, as `evidence_client.CANDIDATES`.
CANDIDATES = 10
# Let later reads of one host finish across several paced admissions, with a bounded wait.
SITE_QUEUE_ALLOWANCE_S = 6.0


@dataclass(frozen=True)
class _Answer:
    search: SearchResponse
    search_s: float
    pages: tuple[PageRead, ...]


def register(app: FastAPI, engine: ScrapeEngine, gate: PolicyGate, search: SearxngClient) -> None:
    @app.post("/v1/evidence")
    async def evidence(body: EvidenceRequest, request: Request) -> EvidenceAnswer:
        return await run(engine, gate, body, request, search)


async def run(
    engine: ScrapeEngine,
    gate: PolicyGate,
    body: EvidenceRequest,
    request: Request,
    search: SearxngClient,
) -> EvidenceAnswer:
    loop = asyncio.get_running_loop()
    received: float = getattr(request.state, "received", None) or loop.time()
    settings = gate.settings
    queue_allowance = min(body.wait_s, SITE_QUEUE_ALLOWANCE_S) if body.options.site else 0
    reads = EarlyReadSet(
        engine,
        pages=body.pages,
        table_query=body.query,
        # Early reads end with the call at the latest; the order sets the deadline.
        until=received + search.settings.timeout_s + body.wait_s + queue_allowance,
        prefer_s=settings.evidence.prefer_render_s,
        most=settings.evidence_early.most,
        queue_allowance_s=queue_allowance,
        spares=settings.evidence_spares,
        # A search restricted to one site reads `pages` (evidence_client.enough).
        enough=None if body.options.site else settings.evidence_enough,
        # A site restriction has its own allowance for pages queued behind each other.
        extend_s=settings.evidence_extend.extra_s if body.extend and not body.options.site else 0,
    )
    work = asyncio.ensure_future(_answer(search, reads, body, settings))
    gone = asyncio.ensure_future(_disconnected(request))
    try:
        await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        gone.cancel()
        if not work.done():
            # The caller went away (or this request was cancelled): stop the search and
            # every read.
            work.cancel()
            await asyncio.wait({work})
    elapsed_ms = int((loop.time() - received) * 1000)
    if work.cancelled():
        request.state.log_fields = {"tier": "evidence", "status": "cancelled"}
        return EvidenceAnswer(
            search=SearchResponse(query=body.query),
            pages=(),
            search_ms=0,
            elapsed_ms=elapsed_ms,
        )
    answer = work.result()
    search_ms = int((answer.search_s - received) * 1000)
    request.state.log_fields = {
        **_log_fields(answer.pages, reads.unwinding()),
        **reads.counts(),
        "search_ms": search_ms,
        "results": len(answer.search.results),
    }
    loop.call_later(CHECK_AFTER_S, _check, reads)
    return EvidenceAnswer(
        search=answer.search,
        pages=tuple(map(_page, answer.pages)),
        search_ms=search_ms,
        elapsed_ms=elapsed_ms,
    )


async def _answer(
    search: SearxngClient, reads: EarlyReadSet, body: EvidenceRequest, settings: Settings
) -> _Answer:
    early = settings.evidence_early

    def agree(lists: tuple[EngineList, ...]) -> None:
        for url in agreed(lists, top=early.top, engines=early.engines, site=body.options.site):
            # A scan needs the final read deadline to return its partial count in time.
            if not table_url(url):
                reads.begin(url)

    loop = asyncio.get_running_loop()
    records = _records(body)
    for url in records if early.enabled else ():
        # Named by the question itself, they need no search: read while it runs.
        reads.begin(url)
    try:
        response = await search.search(
            body.query, body.options, on_answer=agree if early.enabled else None
        )
        response = _with_records(response, body.options, records)
        searched = loop.time()
        candidates = collapse(response.results)[:CANDIDATES]
        urls = tuple(result.url for result in candidates)
        reads.order(
            urls,
            deadline=searched + body.wait_s - REPLY_S,
            reply_after_s=settings.evidence_reply.after_s,
            question=body.query,
            snippets=tuple(result.snippet for result in candidates),
        )
        pages = await reads.read() if urls else ()
    finally:
        # A failed or abandoned search leaves no read begun early running.
        reads.abandon()
    return _Answer(response, searched, pages)


def _records(body: EvidenceRequest) -> tuple[str, ...]:
    """The publisher's own records a plainly financial question names (finance_records.py).

    On 2026-11-26 agents never found them: an insider question was answered from an
    aggregator, a three-company quote from one third-party site. A search the caller
    restricted to one site gets none.
    """
    return () if body.options.site else finance_records(body.query)


def _with_records(
    response: SearchResponse, options: SearchOptions, records: tuple[str, ...]
) -> SearchResponse:
    """The records first, marked as primary sources: read first and counted in `pages`."""
    for slot, url in enumerate(records):
        record = SearchResult(title=record_title(url), url=url)
        response = with_primary(response, options, record, slot=slot)
    return response
