"""`/v1/evidence`: an `evidence` call's search and page reads in one request.

docs/DESIGN.md section 10, Evidence for a question, Reading while the search runs. The
search is the one `/v1/search` runs. While its engines answer, the pages the first of them
agree on begin to be read (search/agreement.py, early_reads.py); when it ends, its first ten
distinct results (result_copies.py) are read as `/v1/evidence-read` reads them, a read begun
early keeping its place only for the address it was begun for or one it landed on
(early_reads.py): another address of what looks like the same page is read for itself. The
read budget starts at the end of the search and adds a bounded allowance for requested
site-scoped reads delayed at a host that has already
answered. A caller that goes away ends the search and the reads at once.
"""

import asyncio
import contextvars
import logging
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass

from fastapi import FastAPI, Request

from hearth.answers.evidence.bodies import government_page, government_question, read_priority
from hearth.answers.evidence.compose import begin_picking
from hearth.answers.evidence.early_reads import EarlyReadSet
from hearth.answers.evidence.official import with_primary
from hearth.answers.evidence.read_set import PageRead
from hearth.answers.evidence.site_order import prefer_detail
from hearth.answers.evidence.wording import wording
from hearth.answers.records.publisher_records import Record, records
from hearth.answers.records.runtime import asked
from hearth.cache.kept import KeptConnection
from hearth.changes.runtime_reading import runtime_key
from hearth.config import EvidenceEarlySettings, Settings
from hearth.daemon.evidence import (
    CHECK_AFTER_S,
    REPLY_S,
    _check,
    _disconnected,
    _log_fields,
    _page,
)
from hearth.models import Document, SearchOptions, SearchResponse, SearchResult
from hearth.policy.gate import PolicyGate
from hearth.ports import ScrapeEngine
from hearth.reading.focus import table_url
from hearth.reply_memo import one_reply, remembering
from hearth.search.agreement import agreed
from hearth.search.backend import pages_in_hand
from hearth.search.client import SearxngClient
from hearth.search.comparison import comparison_queries
from hearth.search.fusion import EngineList
from hearth.search.health import status as search_status
from hearth.search.order_so_far import OrderSoFar
from hearth.search.parsing import SiteFilter, site_content_words, site_filter, site_word_match
from hearth.search.result_copies import collapse
from hearth.search.topic import off_topic_engines
from hearth.tools.requests import EvidenceAnswer, EvidenceRequest

# The results offered to the reads, as `evidence_client.CANDIDATES`.
CANDIDATES = 10
# Let later reads of one host finish across several paced admissions, with a bounded wait.
SITE_QUEUE_ALLOWANCE_S = 6.0
# How long after the search a record's own reading may take to name a second record (the
# works citing a paper need its id). OpenAlex answered in about a second (2026-11-26).
FOLLOW_S = 3.0
# The default size of an `evidence` reply; what early picking reuses does not depend on it.
PICK_CHARS = 4_000
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Answer:
    search: SearchResponse
    search_s: float
    pages: tuple[PageRead, ...]


def register(
    app: FastAPI,
    engine: ScrapeEngine,
    gate: PolicyGate,
    search: SearxngClient,
    kept: KeptConnection,
) -> None:
    @app.post("/v1/evidence")
    async def evidence(body: EvidenceRequest, request: Request) -> EvidenceAnswer:
        return await run(engine, gate, body, request, search, kept)


async def run(
    engine: ScrapeEngine,
    gate: PolicyGate,
    body: EvidenceRequest,
    request: Request,
    search: SearxngClient,
    kept: KeptConnection | None = None,
    *,
    each_item: bool = False,
) -> EvidenceAnswer:
    """`each_item`: search each item of an explicit comparison, as a plain search does."""
    with kept.during() if kept is not None else nullcontext():
        return await _run(engine, gate, body, request, search, each_item=each_item)


async def _run(
    engine: ScrapeEngine,
    gate: PolicyGate,
    body: EvidenceRequest,
    request: Request,
    search: SearxngClient,
    *,
    each_item: bool,
) -> EvidenceAnswer:
    loop = asyncio.get_running_loop()
    received: float = getattr(request.state, "received", None) or loop.time()
    settings = gate.settings
    scoped = site_filter(body.query, body.options.site)
    queue_allowance = min(body.wait_s, SITE_QUEUE_ALLOWANCE_S) if scoped.active else 0
    enough = settings.evidence_enough
    if not body.extend:  # a `wait_s` the caller set: the first results keep all of it
        enough = enough.model_copy(update={"first_kept_s": 0.0})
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
        enough=None if scoped.active else enough,
        # A site restriction has its own allowance for pages queued behind each other.
        extend_s=settings.evidence_extend.extra_s if body.extend and not scoped.active else 0,
    )
    work = asyncio.ensure_future(_answer(search, reads, body, settings, each_item=each_item))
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
        "search_status": search_status(answer.search),
        "results": len(answer.search.results),
    }
    loop.call_later(CHECK_AFTER_S, _check, reads)
    return EvidenceAnswer(
        search=answer.search,
        pages=tuple(map(_page, answer.pages)),
        search_ms=search_ms,
        elapsed_ms=elapsed_ms,
    )


def _early_steps(
    reads: EarlyReadSet,
    body: EvidenceRequest,
    query: str,
    scoped: SiteFilter,
    named: tuple[Record, ...],
    early: EvidenceEarlySettings,
) -> tuple[Callable[[tuple[EngineList, ...]], None], Callable[[OrderSoFar], None]]:
    """What the call does each time an engine answers, while the search still runs.

    `named` are the records the question names: they come first and count toward `pages`, and
    so does the one a record's own reading may name, which is not known yet (`_followed`).
    """
    own = tuple(record.url for record in named)
    room = max(0, body.pages - sum(record.follow is not None for record in named))

    def agree(lists: tuple[EngineList, ...]) -> None:
        # Do not begin speculative reads on pages agreed only by off-topic engines.
        off_topic = off_topic_engines(query, lists)
        topical = tuple(item for item in lists if item.engine not in off_topic)
        for url in agreed(topical, top=early.top, engines=early.engines, site=scoped):
            # A scan needs the final read deadline to return its partial count in time.
            if not table_url(url):
                reads.begin(url)

    def likely(order: OrderSoFar) -> None:
        # The pages the call would read if the search ended now: read them once enough
        # engines gave this order, before that send their plain requests only.
        pages = [*own, *(url for url in order.urls if url not in own and not table_url(url))]
        if early.settled and order.engines >= early.settled:
            reads.expect(pages[:room], ask_most=early.ahead)
        elif early.ahead:
            top = min(early.ahead_top, room)
            reads.ask_ahead(pages, order.likely(pages[:top]), top=top, most=early.ahead)

    return agree, likely


async def _answer(
    search: SearxngClient,
    reads: EarlyReadSet,
    body: EvidenceRequest,
    settings: Settings,
    *,
    each_item: bool = False,
) -> _Answer:
    early = settings.evidence_early
    request = wording(body.query)

    scoped = site_filter(body.query, body.options.site)

    named = _records(body, request.query)
    agree, likely = _early_steps(reads, body, request.query, scoped, named, early)
    # `site:` in the question restricts a search as the option does; its pages share a host.
    ordering = early.enabled and not scoped.active and bool(early.ahead or early.settled)
    loop = asyncio.get_running_loop()
    if early.pick and remembering():  # only this process's own reply finds the work again
        reads.on_read = lambda document: _pick(document, body.query)
    in_hand = asyncio.Event()
    pages_in_hand.set(in_hand if early.enabled and early.settled else None)
    watching = asyncio.create_task(reads.in_hand(in_hand, settings.evidence_reply.after_s))
    for record in named if early.enabled else ():
        # Named by the question itself, they need no search: read while it runs.
        reads.begin(record.url)
    try:
        # The engines return their first page either way. Keep the fused listings long
        # enough to find a government source below the visible cutoff (VAT threshold).
        options = body.options
        extended_list = not (scoped.active or options.time_range) and government_question(
            body.query
        )
        if extended_list:
            options = options.model_copy(update={"max_results": 50})
        with one_reply():  # each order so far reuses what the one before worked out
            response = await search.search(
                request.query,
                options,
                on_answer=agree if early.enabled else None,
                on_order=likely if ordering else None,
                single_form=not each_item and bool(comparison_queries(request.query)),
            )
        preferred = frozenset(
            r.url for r in response.results if request.preference and request.prefers(r)
        )
        if request.query != body.query:
            results = response.results
            if preferred:
                results = tuple(sorted(results, key=lambda r: r.url not in preferred))
            response = response.model_copy(update={"query": body.query, "results": results})
        if extended_list:
            response = _official_listings(response, body.options.max_results)
        # The read budget starts at the end of the search; a record that names another
        # waits for its reading inside that budget.
        searched = loop.time()
        named = await _followed(reads, named, searched + min(FOLLOW_S, body.wait_s))
        response = _with_records(response, body.options, named)
        response = response.for_limit(body.options.max_results)
        if scoped.active and not (options.time_range or named or preferred):
            head = response.results[:CANDIDATES]
            ordered = prefer_detail(head, request.query, body.pages)
            if ordered is not head:
                response = response.model_copy(
                    update={"results": ordered + response.results[CANDIDATES:]}
                )
        candidates = collapse(response.results)[:CANDIDATES]
        urls = tuple(result.url for result in candidates)
        reads.order(
            urls,
            deadline=searched + body.wait_s - REPLY_S,
            reply_after_s=settings.evidence_reply.after_s,
            question=request.query,
            preferred=preferred,
            snippets=tuple(result.snippet for result in candidates),
            titles=tuple(result.title for result in candidates),
        )
        pages = await reads.read() if urls else ()
    finally:
        watching.cancel()
        # A failed or abandoned search leaves no read begun early running.
        reads.abandon()
        reads.drop_asked()
    return _Answer(response, searched, pages)


def _pick(document: Document, question: str) -> None:
    """Pick from a page in a thread while the call waits for its other pages."""
    if not document.ok or not document.markdown or table_url(document.url):
        return
    context = contextvars.copy_context()
    asyncio.get_running_loop().run_in_executor(
        None, context.run, _picked, document, question, PICK_CHARS
    )


def _picked(document: Document, question: str, max_chars: int) -> None:
    try:
        begin_picking(document, question, max_chars)
    except Exception as exc:  # The reply picks from every page itself.
        log.warning("Early picking failed (%s)", type(exc).__name__)


def _official_listings(response: SearchResponse, limit: int) -> SearchResponse:
    """Keep the best-ranked government result within the same listing and reading caps."""
    if len(response.results) <= limit:
        return response
    visible = response.results[:limit]
    if not any(read_priority(item.url, item.title, response.query) for item in visible):
        terms = site_content_words(response.query)
        for item in response.results[limit:]:
            if government_page(item.url, response.query) and site_word_match(item, terms):
                visible = (*visible[:-1], item)
                break
    return response.model_copy(update={"results": visible})


def _records(body: EvidenceRequest, subject: str) -> tuple[Record, ...]:
    """The publisher's own records the question plainly names (publisher_records.py).

    On 2026-11-26 agents never found them: an insider question was answered from an
    aggregator, a bare trial number with another trial, a place's forecast with a zone's.
    A search the caller restricted to one site gets none.
    """
    if site_filter(subject, body.options.site).active:
        return ()
    named = records(subject)
    if not any(runtime_key(r.url) for r in named):
        return named
    current = {a.key for a in asked(subject, current_only=True)}
    return tuple(r for r in named if (key := runtime_key(r.url)) is None or key in current)


async def _followed(
    reads: EarlyReadSet, named: tuple[Record, ...], until: float
) -> tuple[Record, ...]:
    """Each record followed by the record its reading names, when that reading arrives by
    `until`; the second is read as one of the call's pages, like the first."""
    out: list[Record] = []
    for record in named:
        out.append(record)
        task = reads.reading(record.url) if record.follow else None
        if task is None or record.follow is None:
            continue
        left = until - asyncio.get_running_loop().time()
        # Waits without taking the read over: a caller that goes away still cancels this
        # call, and a read that fails or runs out of time leaves the record alone.
        await asyncio.wait({task}, timeout=max(0.0, left))
        if not task.done() or task.cancelled() or task.exception() is not None:
            continue
        doc: Document = task.result()
        if doc.ok and (then := record.follow(doc.markdown)):
            out.append(then)
            reads.begin(then.url)
    return tuple(out)


def _with_records(
    response: SearchResponse, options: SearchOptions, named: tuple[Record, ...]
) -> SearchResponse:
    """The records first, marked as primary sources: read first and counted in `pages`."""
    for slot, record in enumerate(named):
        listing = SearchResult(title=record.title, url=record.url)
        response = with_primary(response, options, listing, slot=slot)
    return response
