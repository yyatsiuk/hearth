"""Read a search's first results so they can be ordered by what the pages say.

The reads go through the same engine as any scrape: the cache first, then the usual
ladder under host policy and pacing, with the paid fallback refused. All of them share
one deadline. Record where unfinished reads were when that budget ran out.
"""

import asyncio
import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from hearth.engine.http_first.turns import PlainTurns, plain_turns
from hearth.engine.ladder.signed_in import signed_in_scope
from hearth.models import Document, PageRead, ScrapeOptions, SearchResult
from hearth.ports import ScrapeEngine
from hearth.reading.timing import HOST_QUEUE, READER_QUEUE, ReadTiming, timing_scope
from hearth.request_context import glance, live_only, standing_in
from hearth.search.features import PAGE_CHARS, READABLE_WORDS, PageText
from hearth.search.snippet_parts import DATES, FAILED, PASSAGE_CHARS, UNREAD, SnippetParts, joined
from hearth.temporal import document_period, permalink_day, requested_period, search_dates

logger = logging.getLogger(__name__)
# Failures that say more about the moment than about the page: a rate limit, a timeout.
_PASSING_BLOCKS = frozenset({"http_429", "rate_limited"})
# Errors that are about this machine's route to the web, never about the page.
_LOCAL_ERRORS = frozenset({"egress_unavailable"})


@dataclass(frozen=True)
class DeepReads:
    documents: Mapping[str, Document]
    gaps: Mapping[str, str]
    date_gaps: Mapping[str, str] = field(default_factory=dict)

    def superseded_by(self, full_reads: Mapping[str, Document]) -> "DeepReads":
        """These full reads stand in for the glances of the same URLs, and their gaps end."""
        return DeepReads(
            {**self.documents, **full_reads},
            {url: why for url, why in self.gaps.items() if url not in full_reads},
            {url: why for url, why in self.date_gaps.items() if url not in full_reads},
        )


class _PlainFirst:
    """How a deep search's page is read (`request_context.StandIn`), as `evidence` reads one.

    The page is asked over plain HTTP, and Chrome starts only if that brings no passing reading
    in time. A passing plain reading answers at once: nothing here waits for a render. The reads
    are only ranked and quoted from, and none is cached as the page.
    """

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline

    def offer(self, final_url: str) -> None:
        pass

    def declined(self) -> None:
        pass

    async def needed(self) -> None:
        pass

    def track(self, work: asyncio.Future[Any]) -> None:
        pass


async def _read_one(
    engine: ScrapeEngine,
    url: str,
    options: ScrapeOptions,
    timing: ReadTiming,
    slot: _PlainFirst | None,
    turns: PlainTurns | None,
) -> Document:
    token, plain = timing_scope.set(timing), standing_in.set(slot)
    plain_turns.set(turns)  # this task's own context
    try:
        return await engine.scrape(url, options)
    finally:
        standing_in.reset(plain)
        timing_scope.reset(token)


def _shared_hosts(urls: Sequence[str]) -> dict[str, PlainTurns]:
    """For each page with another page of its host in the search: the turns of that host."""
    hosts = Counter(urlsplit(url).hostname for url in urls)
    turns = {host: PlainTurns() for host, pages in hosts.items() if pages > 1}
    return {url: turns[host] for url in urls if (host := urlsplit(url).hostname) in turns}


type Enough = Callable[[Mapping[str, Document | None]], bool]


async def read_pages(
    engine: ScrapeEngine,
    urls: Sequence[str],
    timeout_s: float,
    *,
    verify_dates: bool = False,
    enough: Enough | None = None,
) -> DeepReads:
    """The completed documents and reasons for missed readings, by URL.

    `enough` is asked after each read ends, with what the finished reads gave (None for one
    that raised). When it says the rest cannot change the answer, the reads still out are
    released; they are reported as unread, like a read the deadline cut, and none is shown.
    """
    options = ScrapeOptions(timeout_s=timeout_s, fallback=False)
    full = options.model_copy(update={"mode": "full"})
    timings = {url: ReadTiming() for url in urls}
    # A time window is judged by the dates a page shows, some of which only its render has.
    end = asyncio.get_running_loop().time() + timeout_s
    slot = None if verify_dates else _PlainFirst(end)
    turns = {} if verify_dates else _shared_hosts(tuple(timings))
    # A task keeps the context it was created under. Marked live only, these skip the
    # engine's archive and open-copy routes: a copy would send every blocked result of
    # every deep search to the archive, and it is read after the deadline these reads share.
    # They are also glances: ordering needs what a page shows once it is still, and the
    # scroll pass of a full read is most of why ten reads at once missed the deadline.
    with live_only(), glance(), signed_in_scope(None):
        tasks = {
            url: asyncio.create_task(
                _read_one(
                    engine,
                    url,
                    full if verify_dates and permalink_day(url) else options,
                    timing,
                    slot,
                    turns.get(url),
                )
            )
            for url, timing in timings.items()
        }
    if not tasks:
        return DeepReads({}, {})
    try:
        # The engine enforces the same deadline itself; the margin lets it report a timeout.
        await _until_enough(tasks, timeout_s + 1.0, enough)
    finally:
        cancelled = set()
        for url, task in tasks.items():
            if not task.done():
                task.cancel()
                cancelled.add(url)
        await asyncio.gather(*tasks.values(), return_exceptions=True)
    return _collected(tasks, timings, cancelled)


async def _until_enough(
    tasks: Mapping[str, asyncio.Task[Document]], timeout_s: float, enough: Enough | None
) -> None:
    """Return when every read ended, the time is up, or `enough` says the rest cannot matter."""
    if enough is None:
        await asyncio.wait(tasks.values(), timeout=timeout_s)
        return
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    pending = set(tasks.values())
    while pending:
        done, pending = await asyncio.wait(
            pending, timeout=max(0.0, end - loop.time()), return_when=asyncio.FIRST_COMPLETED
        )
        if not done or (pending and enough(_finished(tasks))):
            return


def _finished(tasks: Mapping[str, asyncio.Task[Document]]) -> dict[str, Document | None]:
    return {
        url: None if task.cancelled() or task.exception() is not None else task.result()
        for url, task in tasks.items()
        if task.done()
    }


def _collected(
    tasks: Mapping[str, asyncio.Task[Document]],
    timings: Mapping[str, ReadTiming],
    cancelled: set[str],
) -> DeepReads:
    documents, gaps, date_gaps = {}, {}, {}
    for url, task in tasks.items():
        timing = timings[url]
        if url in cancelled or (timing.page_timeout is not None and timing.page_timeout.expired()):
            date_gaps[url] = UNREAD
        elif task.cancelled() or task.exception() is not None:
            date_gaps[url] = FAILED
        if task.cancelled():
            gaps[url] = _deadline_gap(timing)
        elif (failure := task.exception()) is not None:
            logger.warning(
                {
                    "operation": "search",
                    "event": "deep_read_failed",
                    "reason": type(failure).__name__,
                }
            )
        else:
            document = documents[url] = task.result()
            if _timed_out(document):
                # Navigation stops early to reserve capture time; the page timer can still
                # be live when the browser reports what it saw at that cutoff.
                if timing.reached_page_limit or timing.unrequested() is not None:
                    date_gaps[url] = UNREAD
                gaps[url] = _deadline_gap(timing)
            elif document.block and document.block.kind in _PASSING_BLOCKS:
                gaps[url] = "rate_limited"
    return DeepReads(documents, gaps, date_gaps)


def _timed_out(document: Document) -> bool:
    error = (document.error or "").lower()
    return document.status == "error" and (
        (document.block is not None and document.block.kind == "timeout")
        or "timeout" in error
        or "timed out" in error
    )


def _deadline_gap(timing: ReadTiming) -> str:
    if reason := timing.unrequested():
        return reason
    return "site_started" if timing.site.started else "unknown_phase"


def page_text(document: Document) -> PageText | None:
    """What the ranker may conclude from one read, or None when the read says nothing.

    A timeout or a rate limit is not evidence that the page is unreadable, so the result
    stays unread. Any other failure means an agent following the link gets nothing.
    """
    kind = document.block.kind if document.block else None
    if document.status == "blocked" and kind in _PASSING_BLOCKS:
        return None
    error = document.error or ""
    # A site API that is out of quota or slow fails the same way for every page it serves.
    if document.status == "error" and (
        _timed_out(document) or kind in _LOCAL_ERRORS or error.startswith("Adapter ")
    ):
        return None
    if document.status != "ok" or document.stats.words < READABLE_WORDS:
        return PageText(readable=False)
    dates = search_dates(document)
    return PageText(
        readable=True,
        title=document.title or "",
        text=document.markdown[:PAGE_CHARS],
        words=document.stats.words,
        published=next((d.period.label for d in dates if d.kind == "Published"), None),
        period=document_period(dates),
        dated=next((d for d in reversed(dates) if d.kind in {"Published", "Updated"}), None),
    )


def page_evidence(
    documents: Mapping[str, Document], asked: int, *, gaps: Mapping[str, str] | None = None
) -> tuple[dict[str, PageText], tuple[str, ...]]:
    """What the reads of one deep search say, by URL, and a warning when that is little.

    A warning also keeps the response out of the search cache, so the next identical
    search reads again instead of repeating an order that had no page evidence.
    """
    texts = {url: text for url, doc in documents.items() if (text := page_text(doc)) is not None}
    errors = [url for url in texts if documents[url].status == "error"]
    # One page in forty fails with an error. Half of a search's reads failing that way
    # points at this machine (no network, a crashed browser), not at that many dead pages.
    notes: tuple[str, ...] = ()
    if len(errors) >= 3 and 2 * len(errors) >= len(documents):
        for url in errors:
            del texts[url]
        notes = (
            f"Deep search: {len(errors)} of {asked} page reads failed with errors and were "
            "not used to order the results; check the network and `hearth doctor`.",
        )
    warning = _gap_warning(
        len(texts), asked, gaps or {}, short=not notes and 2 * len(texts) < asked
    )
    return texts, (*notes, warning) if warning else notes


def _gap_warning(read: int, asked: int, gaps: Mapping[str, str], *, short: bool) -> str:
    counts = Counter(gaps.values())
    queue = bool(counts[HOST_QUEUE] or counts[READER_QUEUE])
    if not short and not queue:
        return ""
    reasons = [
        f"{counts[kind]} {label}"
        for kind, label in (
            (HOST_QUEUE, "held at hearth's host admission (including pacing)"),
            (READER_QUEUE, "held by hearth's reader queue"),
            ("site_started", "unfinished after site work began"),
            ("unknown_phase", "unfinished at the deadline (phase unknown)"),
            ("rate_limited", "rate limited"),
        )
        if counts[kind]
    ]
    warning = f"Deep search read {read} of {asked} pages for ranking."
    if reasons:
        warning += " " + ", ".join(reasons) + "."
    if queue:
        warning += " Use scrape on queued URLs separately."
    if short:
        warning += " The order relies mostly on the search engines."
    return warning


def annotate(
    results: tuple[SearchResult, ...],
    reads: DeepReads,
    pages: Mapping[str, PageText],
    query: str | Mapping[str, str],
) -> tuple[SearchResult, ...]:
    """Keep the engine's quote and show what the already-completed page read contributed."""
    # Passage selection imports search.features while the CLI is loading.
    from hearth.answers.passages.select import select  # noqa: PLC0415

    annotated = []
    for result in results:
        page = pages.get(result.url)
        if page is None:
            reason = reads.gaps.get(result.url)
            if reason and reason != "rate_limited":
                annotated.append(
                    result.model_copy(update={"page": PageRead(status="error", reason=reason)})
                )
            else:
                annotated.append(result)
            continue
        doc = reads.documents[result.url]
        reason = doc.block.kind if doc.block else None
        if doc.ok and not page.readable:
            reason = "nearly_empty"
        note = PageRead(status=doc.status, reason=reason, words=doc.stats.words)
        snippet, published = result.snippet, result.published
        if page.readable:
            question = query if isinstance(query, str) else query[result.url]
            excerpt = select(page.text, question, PASSAGE_CHARS)
            passage = excerpt.text.strip()
            if excerpt.matched and passage and passage not in snippet:
                snippet = joined(SnippetParts(snippet, passage))
            published = page.published
            dates = [value.label for value in (page.dated, page.period) if value]
            if page.dated and page.dated.kind == "Published":
                dates.pop(0)
            if (
                page.period
                and (ask := requested_period(question))
                and (stale := ask.note(page.period))
            ):
                dates.append(stale)
            if dates:
                snippet += "\n" + DATES + " · ".join(dates)
        annotated.append(
            result.model_copy(update={"page": note, "snippet": snippet, "published": published})
        )
    return tuple(annotated)
