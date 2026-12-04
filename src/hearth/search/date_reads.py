"""Fill the available places with public page reads under one search deadline."""

import asyncio
from collections.abc import Iterable
from datetime import date
from itertools import islice

from hearth.config import SearchSettings
from hearth.models import Document, SearchOptions
from hearth.ports import ScrapeEngine
from hearth.reading.focus import table_url
from hearth.search.deep import DeepReads, read_pages
from hearth.search.listing_filters import page_date, window_start

# Three times the default page count leaves room to replace stale or failed rows without
# letting one large search put its entire engine inventory on the shared readers.
DATE_READ_LIMIT = 30


async def read_for_window(
    engine: ScrapeEngine,
    urls: Iterable[str],
    options: SearchOptions,
    settings: SearchSettings,
    slots: asyncio.Semaphore,
    prior: DeepReads,
    today: date,
) -> DeepReads:
    """Reuse the deep pass after site filtering and alias merging, under its original deadline."""
    assert options.time_range is not None
    bounds = window_start(options.time_range, today), today
    attempted = prior.documents.keys() | prior.gaps.keys()
    candidates = [
        url for url in urls if not (options.deep and options.scrape_top and table_url(url))
    ]
    places = options.max_results - sum(
        _fills(prior.documents.get(u), bounds) for u in candidates if u not in prior.gaps
    )
    fresh = (u for u in candidates if u not in attempted)
    queue = tuple(islice(fresh, max(0, DATE_READ_LIMIT - len(attempted))))
    if not queue or places <= 0:
        return prior
    try:
        async with asyncio.timeout_at(prior.deadline):
            await slots.acquire()
    except TimeoutError:
        return prior
    try:
        deadline = prior.deadline or asyncio.get_running_loop().time() + settings.deep_timeout_s
        return await _fill(engine, queue, places, settings.deep_results, deadline, prior, bounds)
    finally:
        slots.release()


def _fills(doc: Document | None, bounds: tuple[date, date]) -> bool:
    start, today = bounds
    if doc is None or not doc.ok:
        return False
    dated = page_date(doc)
    return not dated or not (dated.period.first > today or dated.period.last < start)


async def _fill(
    engine: ScrapeEngine,
    urls: tuple[str, ...],
    places: int,
    concurrency: int,
    deadline: float,
    prior: DeepReads,
    bounds: tuple[date, date],
) -> DeepReads:
    remaining = iter(urls)
    documents = dict(prior.documents)
    gaps = dict(prior.gaps)
    clock = asyncio.get_running_loop().time

    async def fill_one() -> None:
        while (seconds := deadline - clock()) > 0 and (url := next(remaining, None)) is not None:
            read = await read_pages(engine, [url], seconds, verify_dates=True)
            documents.update(read.documents)
            gaps.update(read.gaps)
            if url not in read.gaps and _fills(read.documents.get(url), bounds):
                return

    slots = min(len(urls), places)
    open_places = iter(range(slots))

    async def worker() -> None:
        for _ in open_places:
            await fill_one()

    async with asyncio.TaskGroup() as group:
        for _ in range(min(slots, concurrency)):
            group.create_task(worker())
    return DeepReads(documents, gaps)
