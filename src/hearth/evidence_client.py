"""One search, then the first pages read side by side until one wall-clock deadline."""

import asyncio
import logging
from datetime import UTC, datetime

from hearth.daemon.client import ServiceClient
from hearth.daemon.schemas import BatchRequest, SearchRequest
from hearth.evidence import render
from hearth.models import BlockInfo, Document, ScrapeOptions, SearchResponse, SearchResult

log = logging.getLogger(__name__)
# Past the per-page limit, for a reply that is already on its way from the daemon.
GRACE_S = 0.5


async def answer(
    client: ServiceClient, request: SearchRequest, *, pages: int, wait_s: float, max_chars: int
) -> str:
    response = await client.search(request)
    urls = tuple(r.url for r in response.results[:pages])
    documents = await read(client, request, urls, wait_s)
    return render(response, documents, request.query, max_chars)


async def answer_pages(
    client: ServiceClient,
    request: SearchRequest,
    urls: tuple[str, ...],
    *,
    wait_s: float,
    max_chars: int,
) -> str:
    """The same reply for pages the caller names: no search, the given order is the rank."""
    documents = await read(client, request, urls, wait_s)
    results = tuple(
        SearchResult(title=document.title or url, url=url)
        for url, document in zip(urls, documents, strict=True)
    )
    response = SearchResponse(query=request.query, results=results)
    return render(response, documents, request.query, max_chars)


async def read(
    client: ServiceClient, request: SearchRequest, urls: tuple[str, ...], wait_s: float
) -> tuple[Document, ...]:
    """Each page as its own one-page batch; all are given up together after `wait_s`.

    One batch of all pages returns only when its slowest page does, and a batch leaves the
    time a page spends queued out of its limit, so one call could take several times
    `wait_s` (measured 2026-11-19: 14.1 s with a 4 s limit). One batch a page keeps the
    batch's pacing between pages of one host (single reads start a second apart) and lets
    the wait here bound the wall clock: what is not back in time is an unread source. The
    paid fallback is refused: one question must not spend credits on five pages.
    """
    if not urls:
        return ()
    options = ScrapeOptions(timeout_s=wait_s, fallback=False)
    tasks = [asyncio.create_task(_page(client, request, url, options)) for url in urls]
    try:
        await asyncio.wait(tasks, timeout=wait_s + GRACE_S)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return tuple(_outcome(task, url) for task, url in zip(tasks, urls, strict=True))


async def _page(
    client: ServiceClient, request: SearchRequest, url: str, options: ScrapeOptions
) -> Document:
    batch = BatchRequest(cwd=request.cwd, source=request.source, urls=(url,), options=options)
    return (await client.batch(batch))[0]


def _outcome(task: asyncio.Task[Document], url: str) -> Document:
    if task.cancelled():
        return _unread(url, "timeout")
    failure = task.exception()
    if failure is None:
        return task.result()
    # One page's failed call is an unread source, not a failed reply.
    log.warning("Evidence page read failed (%s)", type(failure).__name__)
    return _unread(url, "error")


def _unread(url: str, kind: str) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="error",
        error=kind,
        block=BlockInfo(kind=kind, evidence=kind, suggestion="Read this page on its own."),
        fetched_at=datetime.now(UTC),
    )
