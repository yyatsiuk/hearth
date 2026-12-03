"""One search and the first result pages read in the daemon until one wall-clock deadline.

One daemon call (`/v1/evidence`), so reads may begin while the search runs; against a
daemon from before it, the search and then the reads (`/v1/evidence-read`).
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Protocol

from pydantic import ValidationError

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.named import named_reply
from hearth.answers.evidence.official import with_companion
from hearth.daemon.client import ServiceError
from hearth.daemon.lifecycle import DaemonUnavailable
from hearth.daemon.reply_protocol import Reply
from hearth.daemon.schemas import (
    EvidenceAnswer,
    EvidencePage,
    EvidenceRead,
    EvidenceReadRequest,
    EvidenceRequest,
    SearchRequest,
)
from hearth.engine.urls import with_https
from hearth.models import BlockInfo, Document, SearchResponse, SearchResult
from hearth.reading.window import NAMED_PACING_S
from hearth.search.parsing import site_filter
from hearth.search.result_copies import collapse

log = logging.getLogger(__name__)
# Past `wait_s`, for a reply already on its way: the daemon ends its reads by `wait_s` itself.
# Then the call gives up, and the daemon, seeing its caller go, stops whatever still runs.
GRACE_S = 1.0
# Results offered to the daemon: the next one takes the slot of a page that turns out to be
# another result's page (a redirect).
CANDIDATES = 10


class EvidenceReader(Protocol):
    async def evidence(self, request: EvidenceRequest, /) -> EvidenceAnswer: ...
    async def evidence_read(
        self, request: EvidenceReadRequest, /, *, enough: bool = False
    ) -> EvidenceRead: ...
    async def search(self, request: SearchRequest, /) -> SearchResponse: ...


async def answer(
    client: EvidenceReader,
    request: SearchRequest,
    *,
    pages: int,
    wait_s: float,
    max_chars: int,
    extend: bool = False,
) -> str:
    """`extend`: the caller left `wait_s` at its default (`EvidenceRequest.extend`)."""
    shown, documents = await search_and_read(
        client, request, pages=pages, wait_s=wait_s, extend=extend
    )
    # A spare can read a result below the fifth: every reading the daemon returned is used.
    return await asyncio.to_thread(
        render, shown, documents, request.query, max_chars, page_limit=len(documents)
    )


async def search_and_read(
    client: EvidenceReader,
    request: SearchRequest,
    *,
    pages: int,
    wait_s: float,
    extend: bool = False,
) -> tuple[SearchResponse, tuple[Document, ...]]:
    """The results as the reply shows them and their readings, as `read_results` gives them.

    A failed search fails the call, as it did when the search was its own request.
    """
    body = EvidenceRequest(
        cwd=request.cwd,
        source=request.source,
        query=request.query,
        options=request.options,
        pages=pages,
        wait_s=wait_s,
        extend=extend,
    )
    try:
        reply = await client.evidence(body)
    except ServiceError as exc:
        if exc.status != 404:
            raise
        # A daemon from before `/v1/evidence`.
        response = with_companion(await client.search(request), request.options)
        return await read_results(
            client, request, response, pages=pages, wait_s=wait_s, enough=enough(request)
        )
    results = collapse(reply.search.results)
    candidates = tuple(result.url for result in results[:CANDIDATES])
    read = reply.pages
    if tuple(page.url for page in read) != candidates:
        log.warning("Evidence reads do not match the search results; shown as unread")
        read = _failed(candidates, min(pages, len(candidates)), "error")
    return _shown(reply.search, results, read)


def enough(request: SearchRequest) -> bool:
    """Whether the reply may come once enough readings are in hand (`[evidence_enough]`).

    Not for a search restricted to one site: one host is read two pages at a time, so its
    readings come in pairs and the page that answers is often among the later ones. On 48
    site questions three readings read 37 and 40 gold pages against 43, with 41 and 39
    answers in the reply against 41 (docs/DESIGN.md section 10, Enough readings).
    """
    return not site_filter(request.query, request.options.site).active


async def answer_pages(
    client: EvidenceReader,
    request: SearchRequest,
    urls: tuple[str, ...],
    *,
    wait_s: float,
    max_chars: int,
    named: bool = False,
) -> Reply:
    """Read every distinct named address. Only a default wait excludes local queueing."""
    results = collapse(tuple(SearchResult(title=url, url=url) for url in map(with_https, urls)))
    read = await _read(
        client,
        request,
        tuple(r.url for r in results),
        len(results),
        wait_s,
        enough=False,
        named=named,
    )
    distinct = [
        (r.url, p.document or _unread(r.url, "error"))
        for r, p in zip(results, read, strict=True)
        if p.copy_of is None
    ]
    response = SearchResponse(
        query=request.query,
        results=tuple(SearchResult(title=doc.title or url, url=url) for url, doc in distinct),
    )
    return await asyncio.to_thread(
        named_reply, response, tuple(doc for _, doc in distinct), max_chars, source=request.source
    )


async def read_results(
    client: EvidenceReader,
    request: SearchRequest,
    response: SearchResponse,
    *,
    pages: int,
    wait_s: float,
    enough: bool = False,
    named: bool = False,
) -> tuple[SearchResponse, tuple[Document, ...]]:
    """The results as the reply shows them, and the readings of the first `pages` of them.

    Copies of a result are left out before reading (result_copies.py), and so is a result
    the daemon found to be another result's page, so the next result takes the slot. The
    documents are those of the first results shown, in order. The paid fallback is refused:
    one question must not spend credits on five pages. With `enough` the daemon may answer
    once it holds fewer readings than `pages` (`[evidence_enough]`); pages the caller named
    are all waited for.
    """
    results = collapse(response.results)
    candidates = tuple(result.url for result in results[:CANDIDATES])
    if not candidates:
        return response.model_copy(update={"results": results}), ()
    pages = min(pages, len(candidates))
    read = await _read(client, request, candidates, pages, wait_s, enough=enough, named=named)
    return _shown(response, results, read)


def _shown(
    response: SearchResponse, results: tuple[SearchResult, ...], read: tuple[EvidencePage, ...]
) -> tuple[SearchResponse, tuple[Document, ...]]:
    """Results less those the reads found to be another's page; the documents in order."""
    copies = {index for index, page in enumerate(read) if page.copy_of is not None}
    shown = tuple(result for index, result in enumerate(results) if index not in copies)
    documents = tuple(
        page.document
        for index, page in enumerate(read)
        if index not in copies and page.document is not None
    )
    return response.model_copy(update={"results": shown}), documents


async def _read(
    client: EvidenceReader,
    request: SearchRequest,
    urls: tuple[str, ...],
    pages: int,
    wait_s: float,
    *,
    enough: bool,
    named: bool = False,
) -> tuple[EvidencePage, ...]:
    body = EvidenceReadRequest(
        cwd=request.cwd, source=request.source, urls=urls, pages=pages, wait_s=wait_s, named=named
    )
    # Named pages may wait in hearth's queues up to that much per named page of one host.
    queued_s = len(urls) * NAMED_PACING_S if named else 0
    try:
        async with asyncio.timeout(wait_s + queued_s + GRACE_S):
            read = (await client.evidence_read(body, enough=enough)).pages
        if len(read) == len(urls):
            return read
        kind = "error"
    except TimeoutError:
        kind = "daemon_reply_timeout"
    except (ServiceError, DaemonUnavailable, ValidationError) as exc:
        # A failed call is unread sources, not a failed reply.
        log.warning("Evidence page reads failed (%s)", type(exc).__name__)
        kind = "error"
    return _failed(urls, pages, kind)


def _failed(urls: tuple[str, ...], pages: int, kind: str) -> tuple[EvidencePage, ...]:
    return tuple(
        EvidencePage(url=url, document=_unread(url, kind) if index < pages else None)
        for index, url in enumerate(urls)
    )


def _unread(url: str, kind: str) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="error",
        error=kind,
        block=BlockInfo(kind=kind, evidence=kind, suggestion="Read this page on its own."),
        fetched_at=datetime.now(UTC),
    )
