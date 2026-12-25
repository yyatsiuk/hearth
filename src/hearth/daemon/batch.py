"""Batch reads retain finished documents and bound the whole call, including queueing."""

import asyncio
import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from hearth.config import Settings
from hearth.connected_browser import quota
from hearth.connected_browser.after_check import AfterCheck
from hearth.connected_browser.service import After, ConnectedBrowser
from hearth.crawl.run import page_filename
from hearth.daemon.batch_protocol import BATCH_LIMIT_S
from hearth.engine.adapters.registries import record_address
from hearth.engine.ladder.sibling_refusals import (
    HostRefusals,
    host_refusals,
    record_refusal,
    sibling_answer,
)
from hearth.engine.ladder.signed_in import BulkAfterCheck, SignedIn, noted, signed_in_scope
from hearth.models import BlockInfo, CrawlPage, CrawlResult, Document, ScrapeOptions
from hearth.origin import normalize_connected_url
from hearth.output.paths import allowed_roots, resolve_output
from hearth.output.render import claim_directory, write_index
from hearth.ports import ScrapeEngine
from hearth.reading.focus import focused, table_url
from hearth.reading.journal import page_read
from hearth.reading.pages import (
    encodable,
    failed_document,
    log_page_error,
    save_page,
    scrape_page,
    unexpected_failure,
)
from hearth.reading.request_budget import current_budget
from hearth.reading.timing import ReadTiming, timeout_step, timing_scope
from hearth.request_context import copy_wait, request_scope
from hearth.text.links import clean_url
from hearth.tools.requests import BatchRequest, BatchRowRequest

BatchTasks = set[asyncio.Task[Document]]

# An eight-page comparison fits without letting one batch spend the whole shared hour.
BATCH_CONNECTED_ATTEMPTS = 10
# As in AfterCheck, leave time to hand the public page back and require time to open a tab.
_REPLY_S = 0.5
_MIN_READ_S = 3.0
_DEADLINE = "the batch deadline"
_SAME_HOST = "the same host refusing another address of this batch a moment ago"


class _CopySearches:
    """How long a batch waits for archived copies of pages their own sites say are gone.

    A copy is looked for while another page is still being read. Once only such searches are
    left and a live page was read, the batch replies. In 630 recorded batches 17 of 241 missing
    pages came back as a copy, 8 to 35 s into the call; no answer rested on one of the copies
    this gives up (2026-12-23). With no live page read, the copies are the reply: all are awaited.
    """

    def __init__(self, pages: int) -> None:
        self._reading, self._searching, self._live = pages, 0, False
        self._unwanted = asyncio.Event()

    @contextmanager
    def searching(self) -> Iterator[asyncio.Event]:
        self._searching += 1
        self._look()
        try:
            yield self._unwanted
        finally:
            self._searching -= 1

    def ended(self, task: asyncio.Task[Document]) -> None:
        self._reading -= 1
        if not task.cancelled() and task.exception() is None:
            page = task.result()
            self._live |= page.ok and not page.meta.get("read_instead")
        self._look()

    def _look(self) -> None:
        if self._live and self._reading == self._searching:
            self._unwanted.set()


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
    browser: ConnectedBrowser | None = None,
) -> tuple[Document, ...]:
    if received is None:
        received = asyncio.get_running_loop().time()
    output = await prepare_output(request, settings)
    results = {
        i: doc async for i, doc in batch_pages(engine, request, output, received, running, browser)
    }
    return tuple(results[i] for i in range(len(request.urls)))


async def batch_pages(
    engine: ScrapeEngine,
    request: BatchRequest,
    output: BatchOutput | None,
    received: float,
    running: BatchTasks | None,
    browser: ConnectedBrowser | None = None,
) -> AsyncGenerator[tuple[int, Document]]:
    loop = asyncio.get_running_loop()
    deadline = received + BATCH_LIMIT_S
    connected = _BatchConnected(browser, deadline) if browser is not None else None
    timings = [ReadTiming(call_deadline=deadline) for _ in request.urls]
    tasks = _start(engine, request, timings, running, connected) if loop.time() < deadline else {}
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
                if connected:
                    connected.public.pop(i, None)
                documents[i] = await _save(output, doc, i, overwrite=request.overwrite)
                if len(documents) < len(request.urls):
                    yield i, documents[i]
    finally:
        for task in pending:
            task.cancel()
    expired = {
        i: (connected.public.get(i) if connected else None)
        or _expired(url, timing, started=bool(tasks), batch=request.urls)
        for i, (url, timing) in enumerate(zip(request.urls, timings, strict=True))
        if i not in documents
    }
    for i, doc in expired.items():
        documents[i] = await _save(output, doc, i, overwrite=request.overwrite)
        if len(documents) < len(request.urls):
            yield i, documents[i]
    if output:
        await _write_index(output, tuple(documents[i] for i in range(len(request.urls))))
    # The last row also confirms an output directory's index was written.
    last = next(reversed(documents))
    yield last, documents[last]


def _start(
    engine: ScrapeEngine,
    request: BatchRequest,
    timings: list[ReadTiming],
    running: BatchTasks | None,
    connected: "_BatchConnected | None",
) -> dict[asyncio.Task[Document], int]:
    tasks: dict[asyncio.Task[Document], int] = {}
    # One host's certain refusal answers its other addresses in this batch.
    refusals = host_refusals.set(HostRefusals())
    # Pages written to files are kept, so a copy is worth its wait there.
    copies = None if request.out_dir else _CopySearches(len(request.urls))
    waiting = copy_wait.set(copies)
    with request_scope("batch"):
        for i, timing in enumerate(timings):
            task = asyncio.create_task(_read(engine, request, i, timing, connected))
            tasks[task] = i
            if copies is not None:
                task.add_done_callback(copies.ended)
            if running is not None:
                running.add(task)
                task.add_done_callback(running.discard)
    copy_wait.reset(waiting)
    host_refusals.reset(refusals)
    return tasks


async def _read(
    engine: ScrapeEngine,
    request: BatchRequest,
    i: int,
    timing: ReadTiming,
    connected: "_BatchConnected | None",
) -> Document:
    url = request.urls[i]
    with page_read(url) as page:
        try:
            return page.returned(await _attempt(engine, request, i, timing, connected))
        except asyncio.CancelledError:
            # Only the batch deadline returns a synthetic timeout for an unfinished read.
            # Closing a stream early cancels work without returning another document.
            deadline = timing.call_deadline
            if (
                deadline is not None
                and asyncio.get_running_loop().time() >= deadline
                and timing.site.started
                and page.document is None
            ):
                page.returned(_expired(url, timing, started=True, batch=request.urls))
            raise
        except Exception as exc:
            # A step around the read failed; a result already in hand still stands.
            failed = unexpected_failure(url, exc)
            held = connected.public.get(i) if connected else None
            return page.returned(held or timing.retained_document or failed)


async def _attempt(
    engine: ScrapeEngine,
    request: BatchRequest,
    i: int,
    timing: ReadTiming,
    connected: "_BatchConnected | None",
) -> Document:
    url = request.urls[i]
    deadline = timing.call_deadline
    assert deadline is not None
    check = BulkAfterCheck(partial(connected.before_copy, i, url)) if connected else None
    page_deadline = timing.started_at + request.options.budget_s
    # A one-address batch has no siblings to queue behind. Its explicit timeout
    # bounds the whole call, even before the site has answered.
    if len(request.urls) == 1 and request.options.timeout_s is not None:
        timing.call_deadline = deadline = min(deadline, page_deadline)
    limit = asyncio.timeout_at(deadline)

    def retain(public: Document) -> None:
        # Once a block is known, queueing and optional retries share a single read's
        # wall-clock budget. Return the observed refusal if its recovery runs out of time.
        timing.retained_document = public
        if page_deadline < deadline:
            limit.reschedule(page_deadline)

    timing.retain_refusal = retain
    token = timing_scope.set(timing)
    try:
        with signed_in_scope(check):
            async with limit:
                doc = await _read_public(engine, request, url, deadline)
                if doc.status == "blocked" and timing.retained_document is None:
                    retain(doc)
                if connected and check and not check.in_ladder:
                    doc = await connected.after_public(i, url, request.options, doc)
        if asyncio.get_running_loop().time() <= deadline:
            return doc
    except TimeoutError:
        pass
    finally:
        timing.retain_refusal = None
        timing_scope.reset(token)
    if timing.retained_document is not None and page_deadline < deadline:
        record_refusal(timing.retained_document)
        return timing.retained_document
    return (connected.public.get(i) if connected else None) or _expired(
        url, timing, started=True, batch=request.urls
    )


async def _read_public(
    engine: ScrapeEngine, request: BatchRequest, url: str, deadline: float
) -> Document:
    if isinstance(request, BatchRowRequest) and (table_url(url) or record_address(url)):
        with focused(
            request.query if not request.out_dir else None,
            request.max_chars_each,
            deadline=deadline,
        ):
            doc = await scrape_page(engine, url, request.options)
        if request.out_dir and table_url(url) and doc.block and doc.block.kind == "size_limit":
            step = "For matching rows, omit out_dir" + (
                "."
                if request.query
                else " and pass query with row values and an exact column name."
            )
            doc = doc.model_copy(
                update={"block": doc.block.model_copy(update={"suggestion": step})}
            )
    else:
        doc = await scrape_page(engine, url, request.options)
    return doc


async def _save(output: BatchOutput | None, doc: Document, i: int, *, overwrite: bool) -> Document:
    doc = encodable(doc)
    if output is None or not doc.ok:
        return doc
    try:
        return await asyncio.to_thread(
            save_page,
            doc,
            output.directory / page_filename(i + 1, doc.url, output.directory),
            output.roots,
            overwrite=overwrite,
        )
    except Exception as exc:
        error = f"File output failed ({log_page_error('page_write_failed', exc)})."
        return doc.model_copy(update={"status": "error", "error": error, "saved_path": None})


def _expired(
    url: str, timing: ReadTiming, *, started: bool, batch: tuple[str, ...] = ()
) -> Document:
    if timing.retained_document is not None:
        return timing.retained_document
    queued = timing.reader.started or timing.host.started
    not_started = not started or (queued and not timing.site.started)
    evidence = (
        timing.describe("Read did not start before the batch deadline")
        if not_started
        else timing.describe_timeout("Read timed out")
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
            suggestion=(_behind_batch(url, batch) if not_started else "") or timeout_step(timing),
        ),
    )


def _behind_batch(url: str, batch: tuple[str, ...]) -> str:
    """A page that never started behind its own batch's pages on that host was not refused."""
    host = _host(url)
    same = sum(_host(other) == host for other in batch)
    if not host or same < 2:
        return ""
    return (
        f"Read it again in a separate call or a smaller batch: {same} of this batch's "
        f"{len(batch)} addresses are on {host}, and hearth spaces requests to one host."
    )


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""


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


class _BatchConnected:
    def __init__(self, browser: ConnectedBrowser, deadline: float) -> None:
        self.browser = browser
        self.deadline = deadline
        self.lock = asyncio.Lock()
        self.attempts = 0
        self.public: dict[int, Document] = {}

    async def before_copy(
        self,
        index: int,
        requested: str,
        url: str,
        options: ScrapeOptions,
        public: Document,
        _deadline: float,
    ) -> SignedIn | None:
        self.public[index] = public
        if not self.browser.gate.settings.connected_any_site.enabled:
            return None
        attempt = _PageAttempt(self, index, public, options.budget_s)
        # The optional retry has always had a separate budget from the public read.
        budget = current_budget.get()
        with budget.queued() if budget is not None else nullcontext():
            token = current_budget.set(None)
            try:
                decision_deadline = max(
                    self.deadline + _REPLY_S, asyncio.get_running_loop().time() + 4
                )
                outcome = await AfterCheck(attempt, requested)(
                    url, options, public, decision_deadline
                )
            finally:
                current_budget.reset(token)
        return _skip_note(attempt.skipped) if attempt.skipped else outcome

    async def after_public(
        self, index: int, requested: str, options: ScrapeOptions, public: Document
    ) -> Document:
        """Injected engines without the ladder can still offer their public result."""
        url = clean_url(requested)
        if url is None:
            return public
        outcome = await self.before_copy(index, requested, url, options, public, self.deadline)
        if outcome is None or outcome.document is None:
            return noted(public, outcome)
        return _connected_result(public, outcome.document)


class _PageAttempt:
    """Only pages that AfterCheck would send to Chrome join the queue."""

    def __init__(
        self, batch: _BatchConnected, index: int, public: Document, budget_s: float
    ) -> None:
        self.batch, self.index, self.public = batch, index, public
        self.budget_s = budget_s
        self.gate = batch.browser.gate
        self.skipped = ""

    def status(self) -> dict[str, object]:
        return self.batch.browser.status()

    async def scrape(
        self, url: str, options: ScrapeOptions, *, automatic: bool, after: After = "login"
    ) -> Document:
        if after == "login" and not await self._account_allowed(url):
            return failed_document(url, "Host policy refused this read")
        batch = self.batch
        batch.public[self.index] = noted(self.public, _skip_note(_DEADLINE))
        ends = batch.deadline - _REPLY_S
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout_at(ends):
                async with batch.lock:
                    if sibling_answer(url, options) is not None:
                        # Another address of this host was refused meanwhile, by both readers
                        # or for good (sibling_refusals.py): this one does not open a tab.
                        return self._skip(url, _SAME_HOST)
                    remaining = ends - loop.time()
                    if remaining < _MIN_READ_S or batch.attempts >= BATCH_CONNECTED_ATTEMPTS:
                        reason = _DEADLINE if remaining < _MIN_READ_S else "the batch limit"
                        return self._skip(url, reason)
                    if not self.gate.settings.connected_any_site.enabled:
                        return failed_document(url, "Any-site mode was turned off")
                    batch.attempts += 1
                    bounded = options.model_copy(
                        update={"timeout_s": min(self.budget_s, options.budget_s, remaining)}
                    )
                    result = await batch.browser.scrape(
                        url, bounded, automatic=automatic, after=after
                    )
        except TimeoutError:
            return self._skip(url, _DEADLINE)
        ceilings = {
            quota.CEILING: "the hourly limit for this origin",
            quota.TOTAL_CEILING: "the shared hourly limit",
        }
        return self._skip(url, ceilings[result.error]) if result.error in ceilings else result

    async def _account_allowed(self, requested: str) -> bool:
        # AfterCheck's account path delegates these checks to the browser. Apply them
        # before queueing so a protected or policy-vetoed account page gets no retry hint.
        mode = self.gate.settings.connected_any_site
        try:
            url = normalize_connected_url(requested)
        except ValueError:
            return False
        if not mode.enabled or mode.protected(urlsplit(url).hostname or ""):
            return False
        admission = await self.gate.allows_connected(url)
        return admission.allowed and admission.retry_on_block

    def _skip(self, url: str, reason: str) -> Document:
        self.skipped = reason
        return failed_document(url, reason)


def _skip_note(reason: str) -> SignedIn:
    # A single read meets the same hourly limit; only the deadline and the batch cap are the
    # batch's own.
    step = "Retry after that hour has passed." if "hourly" in reason else "Read this address alone."
    message = f"Skipped the retry through your Chrome due to {reason}."
    if reason != _SAME_HOST:
        message += " " + step
    return SignedIn(warning=message, step=message)


def _connected_result(public: Document, connected: Document) -> Document:
    before, after = public.diagnostics, connected.diagnostics
    routes = dict.fromkeys((*before.egress_routes, before.egress, *after.egress_routes))
    return connected.model_copy(
        update={
            "diagnostics": after.model_copy(
                update={
                    "attempts": before.attempts + after.attempts,
                    "egress": "connected_browser",
                    "egress_routes": tuple(routes),
                }
            )
        }
    )
