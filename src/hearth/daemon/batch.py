"""Batch reads retain finished documents and bound the whole call, including queueing."""

import asyncio
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from hearth.config import Settings
from hearth.crawl import page_filename
from hearth.daemon.batch_protocol import BATCH_LIMIT_S
from hearth.daemon.documents import failed_document, save_page, scrape_page
from hearth.daemon.schemas import BatchRequest, BatchRowRequest
from hearth.models import BlockInfo, CrawlPage, CrawlResult, Document
from hearth.output import allowed_roots, claim_directory, resolve_output, write_index
from hearth.ports import ScrapeEngine
from hearth.read_focus import focused, table_url
from hearth.read_timing import ReadTiming, timing_scope
from hearth.request_context import request_scope

BatchTasks = set[asyncio.Task[Document]]


@dataclass(frozen=True)
class BatchOutput:
    directory: Path
    index: CrawlResult
    roots: tuple[Path, ...]


async def prepare_output(request: BatchRequest, settings: Settings) -> BatchOutput | None:
    if not request.out_dir:
        return None
    roots = tuple(allowed_roots(request.cwd, settings))
    directory = resolve_output(Path(request.cwd) / request.out_dir, roots)
    index = CrawlResult(
        job_id=uuid.uuid4().hex, root=request.urls[0], done=False, out_dir=str(directory)
    )
    await asyncio.to_thread(claim_directory, index, roots, overwrite=request.overwrite)
    return BatchOutput(directory, index, roots)


async def batch_scrape(
    engine: ScrapeEngine,
    request: BatchRequest,
    settings: Settings,
    *,
    received: float | None = None,
    running: BatchTasks | None = None,
) -> tuple[Document, ...]:
    if received is None:
        received = asyncio.get_running_loop().time()
    output = await prepare_output(request, settings)
    results = {i: doc async for i, doc in batch_pages(engine, request, output, received, running)}
    return tuple(results[i] for i in range(len(request.urls)))


async def batch_pages(
    engine: ScrapeEngine,
    request: BatchRequest,
    output: BatchOutput | None,
    received: float,
    running: BatchTasks | None,
) -> AsyncGenerator[tuple[int, Document]]:
    loop = asyncio.get_running_loop()
    deadline = received + BATCH_LIMIT_S
    timings = [ReadTiming() for _ in request.urls]
    tasks = _start(engine, request, timings, deadline, running) if loop.time() < deadline else {}
    pending = set(tasks)
    documents: dict[int, Document] = {}
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending,
                timeout=max(0, deadline - loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                break
            for task in done:
                i = tasks[task]
                doc = (
                    failed_document(request.urls[i], "Read was cancelled.")
                    if task.cancelled()
                    else task.result()
                )
                documents[i] = await _save(output, doc, i, overwrite=request.overwrite)
                if len(documents) < len(request.urls):
                    yield i, documents[i]
    finally:
        for task in pending:
            task.cancel()
    expired = {
        i: _expired(url, timing, started=bool(tasks))
        for i, (url, timing) in enumerate(zip(request.urls, timings, strict=True))
        if i not in documents
    }
    for i, doc in expired.items():
        documents[i] = doc
        if len(documents) < len(request.urls):
            yield i, doc
    if output:
        await _write_index(output, tuple(documents[i] for i in range(len(request.urls))))
    # The last row also confirms an output directory's index was written.
    last = next(reversed(documents))
    yield last, documents[last]


def _start(
    engine: ScrapeEngine,
    request: BatchRequest,
    timings: list[ReadTiming],
    deadline: float,
    running: BatchTasks | None,
) -> dict[asyncio.Task[Document], int]:
    tasks: dict[asyncio.Task[Document], int] = {}
    with request_scope("batch"):
        for i, timing in enumerate(timings):
            task = asyncio.create_task(_read(engine, request, i, timing, deadline))
            tasks[task] = i
            if running is not None:
                running.add(task)
                task.add_done_callback(running.discard)
    return tasks


async def _read(
    engine: ScrapeEngine,
    request: BatchRequest,
    i: int,
    timing: ReadTiming,
    deadline: float,
) -> Document:
    url = request.urls[i]
    token = timing_scope.set(timing)
    try:
        async with asyncio.timeout_at(deadline):
            if isinstance(request, BatchRowRequest) and table_url(url):
                query = request.row_queries[i]
                with focused(
                    query if not request.out_dir else None,
                    request.max_chars_each,
                    deadline=deadline,
                ):
                    doc = await scrape_page(engine, url, request.options)
                if request.out_dir and doc.block and doc.block.kind == "size_limit":
                    step = "For matching rows, omit out_dir" + (
                        "."
                        if query
                        else " and pass query with row values and an exact column name."
                    )
                    doc = doc.model_copy(
                        update={"block": doc.block.model_copy(update={"suggestion": step})}
                    )
            else:
                doc = await scrape_page(engine, url, request.options)
        return (
            doc
            if asyncio.get_running_loop().time() <= deadline
            else _expired(url, timing, started=True)
        )
    except TimeoutError:
        return _expired(url, timing, started=True)
    finally:
        timing_scope.reset(token)


async def _save(output: BatchOutput | None, doc: Document, i: int, *, overwrite: bool) -> Document:
    if output is None:
        return doc
    return await asyncio.to_thread(
        save_page,
        doc,
        output.directory / page_filename(i + 1, doc.url),
        output.roots,
        overwrite=overwrite,
    )


def _expired(url: str, timing: ReadTiming, *, started: bool) -> Document:
    queued = timing.reader.started or timing.host.started
    not_started = not started or (queued and not timing.site.started)
    evidence = timing.describe(
        "Read did not start before the batch deadline" if not_started else "Read timed out"
    )
    return Document(
        url=url,
        final_url=url,
        status="error",
        error=evidence,
        fetched_at=datetime.now(UTC),
        block=BlockInfo(
            kind="not_started" if not_started else "timeout",
            evidence=evidence,
            suggestion="Retry this URL separately if you still need it.",
        ),
    )


async def _write_index(output: BatchOutput, documents: tuple[Document, ...]) -> None:
    pages = tuple(
        CrawlPage(
            url=doc.url,
            title=doc.error or doc.title,
            status=doc.status,
            words=doc.stats.words,
            file=Path(doc.saved_path).name if doc.saved_path else None,
            warnings=doc.diagnostics.warnings,
        )
        for doc in documents
    )
    await asyncio.to_thread(
        write_index,
        output.index.model_copy(update={"done": True, "pages": pages}),
        output.roots,
        kind="batch",
    )
