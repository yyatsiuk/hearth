"""One ordinary search and one bounded batch on the same daemon connection."""

from hearth.daemon.client import ServiceClient
from hearth.daemon.schemas import BatchRequest, SearchRequest
from hearth.evidence import render
from hearth.models import Document, ScrapeOptions


async def answer(
    client: ServiceClient, request: SearchRequest, *, pages: int, wait_s: float, max_chars: int
) -> str:
    response = await client.search(request)
    urls = tuple(r.url for r in response.results[:pages])
    documents: tuple[Document, ...] = ()
    if urls:
        batch = BatchRequest(
            cwd=request.cwd,
            source=request.source,
            urls=urls,
            options=ScrapeOptions(timeout_s=wait_s, fallback=False),
        )
        documents = await client.batch(batch)
    return render(response, documents, request.query, max_chars)
