"""One search and the first result pages read in the daemon until one wall-clock deadline.

One daemon call (`/v1/evidence`), so reads may begin while the search runs; against a
daemon from before it, the search and then the reads (`/v1/evidence-read`).
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import NamedTuple, Protocol

from pydantic import ValidationError

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.listed import render_listed
from hearth.answers.evidence.named import named_reply
from hearth.answers.evidence.official import with_companion
from hearth.models import BlockInfo, Document, SearchResponse, SearchResult
from hearth.reading.window import NAMED_PACING_S
from hearth.search.parsing import site_filter
from hearth.search.result_copies import LeftOut, collapse_noted, request_key
from hearth.text.urls import with_https
from hearth.tools.reply import Reply
from hearth.tools.requests import (
    EvidenceAnswer,
    EvidencePage,
    EvidenceRead,
    EvidenceReadRequest,
    EvidenceRequest,
    SearchRequest,
)
from hearth.tools.service_errors import DaemonUnavailable, ServiceError

log = logging.getLogger(__name__)
# Past `wait_s`, for a reply already on its way: the daemon ends its reads by `wait_s` itself.
# Then the call gives up, and the daemon, seeing its caller go, stops whatever still runs.
GRACE_S = 1.0
# Results offered to the daemon: the next one takes the slot of a page that turns out to be
# another result's page (a redirect).
CANDIDATES = 10


class _Shown(NamedTuple):
    response: SearchResponse
    documents: tuple[Document, ...]
    left_out: tuple[LeftOut, ...]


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
    shown, documents, left_out = await _search_and_read(
        client, request, pages=pages, wait_s=wait_s, extend=extend
    )
    # A spare can read a result below the fifth: every reading the daemon returned is used.
    return await asyncio.to_thread(
        render,
        shown,
        documents,
        request.query,
        max_chars,
        page_limit=len(documents),
        left_out=left_out,
    )


async def listed_answer(
    client: EvidenceReader,
    request: SearchRequest,
    *,
    pages: int,
    wait_s: float,
    max_chars: int,
) -> tuple[SearchResponse, str]:
    """`answer` for `search`: `max_chars` of passages, then every other result.

    No text without a result: the caller says whether the search failed or found nothing.
    """
    shown, documents, left_out = await _search_and_read(
        client, request, pages=pages, wait_s=wait_s, extend=True
    )
    if not shown.results:
        return shown, ""
    text = await asyncio.to_thread(
        render_listed,
        shown,
        documents,
        request.query,
        max_chars,
        left_out=left_out,
    )
    return shown, text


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
    shown, documents, _ = await _search_and_read(
        client, request, pages=pages, wait_s=wait_s, extend=extend
    )
    return shown, documents


async def _search_and_read(
    client: EvidenceReader,
    request: SearchRequest,
    *,
    pages: int,
    wait_s: float,
    extend: bool,
) -> _Shown:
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
        return await _read_results(
            client, request, response, pages=pages, wait_s=wait_s, enough=enough(request)
        )
    results, left_out = collapse_noted(reply.search.results)
    candidates = tuple(result.url for result in results[:CANDIDATES])
    read = reply.pages
    if tuple(page.url for page in read) != candidates:
        log.warning("Evidence reads do not match the search results; shown as unread")
        read = _failed(candidates, min(pages, len(candidates)), "error")
    return _shown(reply.search, results, read, left_out)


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
    """Read every address the caller named. Only a default wait excludes local queueing.

    An address is another's copy only when it asks for the same thing (`request_key`). The
    other order of a repeated parameter or a `.md` suffix can show other content, and the
    caller named it: it is read. An address left out of the reading is named in the reply.
    """
    distinct, repeated = _distinct(tuple(map(with_https, urls)))
    results = tuple(SearchResult(title=url, url=url) for url in distinct)
    read = await _read(
        client,
        request,
        distinct,
        len(results),
        wait_s,
        enough=False,
        named=named,
    )
    shown = [
        (r.url, p.document or _unread(r.url, "error"))
        for r, p in zip(results, read, strict=True)
        if p.copy_of is None
    ]
    response = SearchResponse(
        query=request.query,
        results=tuple(SearchResult(title=doc.title or url, url=url) for url, doc in shown),
    )
    return await asyncio.to_thread(
        named_reply,
        response,
        tuple(doc for _, doc in shown),
        max_chars,
        source=request.source,
        left_out=(*repeated, *_landed_copies(results, read)),
    )


def _distinct(urls: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[LeftOut, ...]]:
    """The addresses that each ask for something, and those that repeat an earlier request."""
    first: dict[str, str] = {}
    repeated = []
    for url in urls:
        key = request_key(url)
        if key in first:
            repeated.append(LeftOut(url, first[key]))
        else:
            first[key] = url
    return tuple(first.values()), tuple(repeated)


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

    Probable copies of a result are left out before reading (result_copies.py), and so is a
    result the daemon found to be another result's page, so the next result takes the slot.
    The documents are those of the first results shown, in order. The paid fallback is
    refused: one question must not spend credits on five pages. With `enough` the daemon may
    answer once it holds fewer readings than `pages` (`[evidence_enough]`); pages the caller
    named are all waited for.
    """
    shown, documents, _ = await _read_results(
        client, request, response, pages=pages, wait_s=wait_s, enough=enough, named=named
    )
    return shown, documents


async def _read_results(
    client: EvidenceReader,
    request: SearchRequest,
    response: SearchResponse,
    *,
    pages: int,
    wait_s: float,
    enough: bool,
    named: bool = False,
) -> _Shown:
    results, left_out = collapse_noted(response.results)
    candidates = tuple(result.url for result in results[:CANDIDATES])
    if not candidates:
        return _Shown(response.model_copy(update={"results": results}), (), left_out)
    pages = min(pages, len(candidates))
    read = await _read(client, request, candidates, pages, wait_s, enough=enough, named=named)
    return _shown(response, results, read, left_out)


def _landed_copies(
    results: tuple[SearchResult, ...], read: tuple[EvidencePage, ...]
) -> tuple[LeftOut, ...]:
    """The results the reads found to be another result's page, each with that result."""
    copies = []
    for index, page in enumerate(read):
        if page.copy_of is None:
            continue
        kept = page.copy_of
        # A copy of a copy is the page of the result it ended on.
        while 0 <= kept < len(read) and read[kept].copy_of is not None:
            kept = read[kept].copy_of or 0
        if 0 <= kept < len(results):
            copies.append(LeftOut(results[index].url, results[kept].url))
    return tuple(copies)


def _shown(
    response: SearchResponse,
    results: tuple[SearchResult, ...],
    read: tuple[EvidencePage, ...],
    left_out: tuple[LeftOut, ...] = (),
) -> _Shown:
    """Results less those the reads found to be another's page; the documents in order."""
    copies = {index for index, page in enumerate(read) if page.copy_of is not None}
    shown = tuple(result for index, result in enumerate(results) if index not in copies)
    documents = tuple(
        page.document
        for index, page in enumerate(read)
        if index not in copies and page.document is not None
    )
    return _Shown(
        response.model_copy(update={"results": shown}),
        documents,
        (*left_out, *_landed_copies(results, read)),
    )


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
