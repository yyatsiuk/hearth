"""One search, then the first result pages read in the daemon until one wall-clock deadline."""

import asyncio
import logging
from datetime import UTC, datetime

from pydantic import ValidationError

from hearth.daemon.client import ServiceClient, ServiceError
from hearth.daemon.lifecycle import DaemonUnavailable
from hearth.daemon.schemas import EvidencePage, EvidenceReadRequest, SearchRequest
from hearth.evidence import render
from hearth.models import BlockInfo, Document, SearchResponse, SearchResult
from hearth.result_copies import collapse

log = logging.getLogger(__name__)
# Past `wait_s`, for a reply already on its way: the daemon ends its reads by `wait_s` itself.
# Then the call gives up, and the daemon, seeing its caller go, stops whatever still runs.
GRACE_S = 1.0
# Results offered to the daemon: the next one takes the slot of a page that turns out to be
# another result's page (a redirect).
CANDIDATES = 10


async def answer(
    client: ServiceClient, request: SearchRequest, *, pages: int, wait_s: float, max_chars: int
) -> str:
    response = await client.search(request)
    shown, documents = await read_results(
        client, request, response, pages=pages, wait_s=wait_s, enough=enough(request)
    )
    # A spare can read a result below the fifth: every reading the daemon returned is used.
    return render(shown, documents, request.query, max_chars, page_limit=len(documents))


def enough(request: SearchRequest) -> bool:
    """Whether the reply may come once enough readings are in hand (`[evidence_enough]`).

    Not for a search restricted to one site: one host is read two pages at a time, so its
    readings come in pairs and the page that answers is often among the later ones. On 48
    site questions three readings read 37 and 40 gold pages against 43, with 41 and 39
    answers in the reply against 41 (docs/DESIGN.md section 10, Enough readings).
    """
    return request.options.site is None


async def answer_pages(
    client: ServiceClient,
    request: SearchRequest,
    urls: tuple[str, ...],
    *,
    wait_s: float,
    max_chars: int,
) -> str:
    """The same reply for pages the caller names: no search, the given order is the rank."""
    named = SearchResponse(
        query=request.query, results=tuple(SearchResult(title=url, url=url) for url in urls)
    )
    shown, documents = await read_results(client, request, named, pages=len(urls), wait_s=wait_s)
    results = tuple(
        SearchResult(title=document.title or result.url, url=result.url)
        for result, document in zip(shown.results, documents, strict=False)
    )
    response = SearchResponse(query=request.query, results=results)
    return render(response, documents, request.query, max_chars)


async def read_results(
    client: ServiceClient,
    request: SearchRequest,
    response: SearchResponse,
    *,
    pages: int,
    wait_s: float,
    enough: bool = False,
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
    read = await _read(client, request, candidates, pages, wait_s, enough=enough)
    copies = {index for index, page in enumerate(read) if page.copy_of is not None}
    shown = tuple(result for index, result in enumerate(results) if index not in copies)
    documents = tuple(
        page.document
        for index, page in enumerate(read)
        if index not in copies and page.document is not None
    )
    return response.model_copy(update={"results": shown}), documents


async def _read(
    client: ServiceClient,
    request: SearchRequest,
    urls: tuple[str, ...],
    pages: int,
    wait_s: float,
    *,
    enough: bool,
) -> tuple[EvidencePage, ...]:
    body = EvidenceReadRequest(
        cwd=request.cwd, source=request.source, urls=urls, pages=pages, wait_s=wait_s
    )
    try:
        async with asyncio.timeout(wait_s + GRACE_S):
            read = (await client.evidence_read(body, enough=enough)).pages
        if len(read) == len(urls):
            return read
        kind = "error"
    except TimeoutError:
        kind = "timeout"
    except (ServiceError, DaemonUnavailable, ValidationError) as exc:
        # A failed call is unread sources, not a failed reply.
        log.warning("Evidence page reads failed (%s)", type(exc).__name__)
        kind = "error"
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
